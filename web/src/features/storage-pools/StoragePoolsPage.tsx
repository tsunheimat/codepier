import { useEffect, useState } from 'preact/hooks';
import {
  devicesApi,
  poolsApi,
  type DeviceItem,
  type StorageMapping,
  type StoragePool,
} from '../../domains/api';
import { useI18n } from '../../i18n';
import { useSession } from '../../core/session';
import { useSafeMutation } from '../../core/mutations';
import { Drawer, Modal, MutationAlert, StatusDot } from '../../ui/components';

function slugBase(name: string): string {
  const cleaned = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return '/pools/' + (cleaned || 'pool-' + Date.now().toString(36));
}

export function StoragePoolsPage() {
  const { t } = useI18n();
  const { toast, revision } = useSession();
  const [pools, setPools] = useState<StoragePool[]>([]);
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [loading, setLoading] = useState(true);

  const [createOpen, setCreateOpen] = useState(false);
  const [createMode, setCreateMode] = useState<'single' | 'multi'>('single');
  const [poolName, setPoolName] = useState('');
  const [abstractBase, setAbstractBase] = useState('');
  const [singleDeviceId, setSingleDeviceId] = useState('');
  const [singlePath, setSinglePath] = useState('');
  const [singleEnableShell, setSingleEnableShell] = useState(true);
  const [multiMappings, setMultiMappings] = useState<Array<{ device_id: string; path: string }>>([
    { device_id: '', path: '' },
  ]);
  const [defaultFsId, setDefaultFsId] = useState('');
  const [defaultShellId, setDefaultShellId] = useState('');
  const [confirmSame, setConfirmSame] = useState(false);

  // Pool detail / mappings drawer
  const [selectedPool, setSelectedPool] = useState<StoragePool | null>(null);
  const [mappings, setMappings] = useState<StorageMapping[]>([]);
  const [newMapDevice, setNewMapDevice] = useState('');
  const [newMapPath, setNewMapPath] = useState('');
  const [newMapConfirm, setNewMapConfirm] = useState(false);

  const mutation = useSafeMutation();

  const load = async () => {
    try {
      const [pRes, dRes] = await Promise.all([poolsApi.list(), devicesApi.list()]);
      setPools(pRes.pools || []);
      setDevices(dRes.devices || []);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [revision]);

  const openPoolDrawer = async (pool: StoragePool) => {
    mutation.reset();
    setSelectedPool(pool);
    setMappings([]);
    const res = await poolsApi.mappings(pool.id);
    setMappings(res.mappings || []);
  };

  const deviceRoots = (
    deviceId: string,
  ): Array<{ path: string; writable?: boolean; allow_tasks?: boolean }> => {
    const dev = devices.find((d) => d.id === deviceId);
    const roots = dev?.info?.roots;
    return Array.isArray(roots)
      ? (roots as Array<{ path: string; writable?: boolean; allow_tasks?: boolean }>)
      : [];
  };

  const onCreatePool = async (e: Event) => {
    e.preventDefault();
    const body: Record<string, unknown> =
      createMode === 'single'
        ? {
            name: poolName.trim(),
            abstract_base: abstractBase.trim() || slugBase(poolName),
            enabled: true,
            default_fs_device_id: singleDeviceId,
            default_shell_device_id: singleEnableShell ? singleDeviceId : null,
            shell_allowed_device_ids: singleEnableShell ? [singleDeviceId] : [],
            mappings: [{ device_id: singleDeviceId, path: singlePath.trim(), enabled: true }],
            confirmed_same_storage: true,
            expected_version: 0,
          }
        : {
            name: poolName.trim(),
            abstract_base: abstractBase.trim() || slugBase(poolName),
            enabled: true,
            default_fs_device_id: defaultFsId || multiMappings[0]?.device_id,
            default_shell_device_id: defaultShellId || null,
            shell_allowed_device_ids: defaultShellId ? [defaultShellId] : [],
            mappings: multiMappings
              .filter((m) => m.device_id && m.path.trim())
              .map((m) => ({ device_id: m.device_id, path: m.path.trim(), enabled: true })),
            confirmed_same_storage: true,
            expected_version: 0,
          };

    const created = await mutation.run((key) => poolsApi.create({ ...body, idempotency_key: key }));
    if (created) {
      toast(`${t('poolsCreate')}：${created.name}`, 'ok');
      setCreateOpen(false);
      setPoolName('');
      setAbstractBase('');
      setSinglePath('');
      await load();
    }
  };

  const onAddMapping = async (e: Event) => {
    e.preventDefault();
    if (!selectedPool) return;
    const added = await mutation.run((key) =>
      poolsApi.createMapping(selectedPool.id, {
        device_id: newMapDevice,
        path: newMapPath.trim(),
        enabled: true,
        confirmed_same_storage: true,
        expected_version: 0,
        idempotency_key: key,
      }),
    );
    if (added) {
      toast(t('poolsAddMapping'), 'ok');
      setNewMapDevice('');
      setNewMapPath('');
      setNewMapConfirm(false);
      const res = await poolsApi.mappings(selectedPool.id);
      setMappings(res.mappings || []);
    }
  };

  const onDeleteMapping = async (m: StorageMapping) => {
    if (!selectedPool) return;
    const ok = await mutation.run(() => poolsApi.deleteMapping(selectedPool.id, m.id, m.version));
    if (ok) {
      const res = await poolsApi.mappings(selectedPool.id);
      setMappings(res.mappings || []);
    }
  };

  const onDeletePool = async (pool: StoragePool) => {
    const ok = await mutation.run(() => poolsApi.remove(pool.id, pool.version));
    if (ok) {
      toast(`${t('delete')}：${pool.name}`, 'ok');
      if (selectedPool?.id === pool.id) setSelectedPool(null);
      await load();
    }
  };

  const deviceName = (id: string | null) => {
    if (!id) return t('none');
    return devices.find((d) => d.id === id)?.name || id;
  };

  return (
    <div class="form-stack">
      <div class="page-header">
        <div>
          <h1 class="page-title">{t('poolsTitle')}</h1>
          <p class="page-subtitle">{t('poolsSubtitle')}</p>
        </div>
        <div class="page-actions">
          <button
            type="button"
            class="btn btn-primary"
            data-create-pool
            onClick={() => {
              mutation.reset();
              setCreateMode('single');
              setSingleDeviceId(devices[0]?.id || '');
              setCreateOpen(true);
            }}
          >
            {t('poolsCreate')}
          </button>
        </div>
      </div>

      <MutationAlert state={mutation} />

      <div class="panel">
        <div class="table-wrap">
          {loading ? (
            <div class="empty-state">{t('loading')}</div>
          ) : pools.length === 0 ? (
            <div class="empty-state">{t('poolsEmpty')}</div>
          ) : (
            <table class="data-table">
              <thead>
                <tr>
                  <th>{t('name')}</th>
                  <th>{t('poolsAbstractBase')}</th>
                  <th>{t('poolsDefaultFs')}</th>
                  <th>{t('poolsDefaultShell')}</th>
                  <th>{t('status')}</th>
                  <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                </tr>
              </thead>
              <tbody>
                {pools.map((pool) => (
                  <tr key={pool.id}>
                    <td>
                      <strong>{pool.name}</strong>
                      <div class="mono muted" style={{ fontSize: '12px' }}>
                        {pool.id}
                      </div>
                    </td>
                    <td class="mono">{pool.abstract_base}</td>
                    <td>{deviceName(pool.default_fs_device_id)}</td>
                    <td>{deviceName(pool.default_shell_device_id)}</td>
                    <td>
                      <StatusDot
                        tone={pool.enabled ? 'ok' : 'muted'}
                        label={pool.enabled ? t('enabled') : t('disabled')}
                      />
                    </td>
                    <td>
                      <div class="row-actions">
                        <button
                          type="button"
                          class="btn btn-sm"
                          onClick={() => void openPoolDrawer(pool)}
                        >
                          {t('poolsMappings')}
                        </button>
                        <button
                          type="button"
                          class="btn btn-sm btn-danger"
                          disabled={mutation.busy}
                          onClick={() => void onDeletePool(pool)}
                        >
                          {t('delete')}
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {createOpen && (
        <Modal
          title={t('poolsCreate')}
          onClose={() => setCreateOpen(false)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setCreateOpen(false)}>
                {t('cancel')}
              </button>
              <button
                type="submit"
                form="create-pool-form"
                class="btn btn-primary"
                disabled={
                  mutation.busy ||
                  mutation.uncertain ||
                  !poolName.trim() ||
                  (createMode === 'single' ? !singleDeviceId || !singlePath.trim() : !confirmSame)
                }
              >
                {mutation.busy ? t('saving') : t('create')}
              </button>
            </>
          }
        >
          <form id="create-pool-form" class="form-stack" onSubmit={onCreatePool}>
            <MutationAlert state={mutation} />
            <div class="segmented">
              <button
                type="button"
                class={createMode === 'single' ? 'active' : ''}
                onClick={() => setCreateMode('single')}
              >
                {t('poolsSingleMode')}
              </button>
              <button
                type="button"
                class={createMode === 'multi' ? 'active' : ''}
                onClick={() => setCreateMode('multi')}
              >
                {t('poolsMultiMode')}
              </button>
            </div>

            <div class="form-grid">
              <div class="field">
                <label>{t('name')}</label>
                <input
                  class="input"
                  required
                  value={poolName}
                  onInput={(e) => setPoolName((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
              <div class="field">
                <label>{t('poolsAbstractBase')}</label>
                <input
                  class="input mono"
                  placeholder={slugBase(poolName || 'workspace')}
                  value={abstractBase}
                  onInput={(e) => setAbstractBase((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
            </div>

            {createMode === 'single' ? (
              <>
                <div class="field">
                  <label>Runner</label>
                  <select
                    class="select"
                    value={singleDeviceId}
                    onChange={(e) => {
                      const id = (e.currentTarget as HTMLSelectElement).value;
                      setSingleDeviceId(id);
                      const roots = deviceRoots(id);
                      if (roots[0]?.path && !singlePath) setSinglePath(roots[0].path);
                    }}
                  >
                    <option value="">— Runner —</option>
                    {devices.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.name} ({d.online ? t('online') : t('offline')})
                      </option>
                    ))}
                  </select>
                </div>
                <div class="field">
                  <label>本機目錄路徑 (allowed_roots 範圍內)</label>
                  <input
                    class="input mono"
                    required
                    placeholder="/srv/projects"
                    value={singlePath}
                    onInput={(e) => setSinglePath((e.currentTarget as HTMLInputElement).value)}
                  />
                  {deviceRoots(singleDeviceId).length > 0 && (
                    <div class="flex-row" style={{ marginTop: '4px' }}>
                      {deviceRoots(singleDeviceId).map((r) => (
                        <button
                          key={r.path}
                          type="button"
                          class="btn btn-sm"
                          onClick={() => setSinglePath(r.path)}
                        >
                          {r.path}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <label class="check-row">
                  <input
                    type="checkbox"
                    checked={singleEnableShell}
                    onChange={(e) =>
                      setSingleEnableShell((e.currentTarget as HTMLInputElement).checked)
                    }
                  />
                  <span>
                    將此 Runner 設為預設 Shell 執行節點（若目錄唯讀或停用 Shell 請取消勾選）
                  </span>
                </label>
              </>
            ) : (
              <>
                {multiMappings.map((row, idx) => (
                  <div key={idx} class="form-grid">
                    <div class="field">
                      <label>Runner #{idx + 1}</label>
                      <select
                        class="select"
                        value={row.device_id}
                        onChange={(e) => {
                          const next = [...multiMappings];
                          next[idx] = {
                            ...next[idx],
                            device_id: (e.currentTarget as HTMLSelectElement).value,
                          };
                          setMultiMappings(next);
                        }}
                      >
                        <option value="">— Runner —</option>
                        {devices.map((d) => (
                          <option key={d.id} value={d.id}>
                            {d.name}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div class="field">
                      <label>掛載路徑</label>
                      <input
                        class="input mono"
                        value={row.path}
                        onInput={(e) => {
                          const next = [...multiMappings];
                          next[idx] = {
                            ...next[idx],
                            path: (e.currentTarget as HTMLInputElement).value,
                          };
                          setMultiMappings(next);
                        }}
                      />
                    </div>
                  </div>
                ))}
                <div>
                  <button
                    type="button"
                    class="btn btn-sm"
                    onClick={() =>
                      setMultiMappings([...multiMappings, { device_id: '', path: '' }])
                    }
                  >
                    + {t('poolsAddMapping')}
                  </button>
                </div>
                <div class="form-grid">
                  <div class="field">
                    <label>{t('poolsDefaultFs')}</label>
                    <select
                      class="select"
                      value={defaultFsId}
                      onChange={(e) => setDefaultFsId((e.currentTarget as HTMLSelectElement).value)}
                    >
                      <option value="">— 自動使用第一個映射 —</option>
                      {multiMappings
                        .filter((m) => m.device_id)
                        .map((m) => (
                          <option key={m.device_id} value={m.device_id}>
                            {deviceName(m.device_id)}
                          </option>
                        ))}
                    </select>
                  </div>
                  <div class="field">
                    <label>{t('poolsDefaultShell')}</label>
                    <select
                      class="select"
                      value={defaultShellId}
                      onChange={(e) =>
                        setDefaultShellId((e.currentTarget as HTMLSelectElement).value)
                      }
                    >
                      <option value="">— 停用 Shell（唯讀儲存池）—</option>
                      {multiMappings
                        .filter((m) => m.device_id)
                        .map((m) => (
                          <option key={m.device_id} value={m.device_id}>
                            {deviceName(m.device_id)}
                          </option>
                        ))}
                    </select>
                  </div>
                </div>
                <label class="check-row">
                  <input
                    type="checkbox"
                    checked={confirmSame}
                    onChange={(e) => setConfirmSame((e.currentTarget as HTMLInputElement).checked)}
                  />
                  <span>{t('poolsConfirmSameStorage')}</span>
                </label>
              </>
            )}
          </form>
        </Modal>
      )}

      {selectedPool && (
        <Drawer
          title={`${selectedPool.name} — ${t('poolsMappings')}`}
          onClose={() => setSelectedPool(null)}
        >
          <div class="form-stack">
            <MutationAlert state={mutation} />
            <div class="panel">
              <div class="table-wrap">
                <table class="data-table">
                  <thead>
                    <tr>
                      <th>Runner</th>
                      <th>路徑</th>
                      <th>能力</th>
                      <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {mappings.map((m) => (
                      <tr key={m.id}>
                        <td>{m.device_name || m.device_id}</td>
                        <td class="mono">{m.path}</td>
                        <td class="secondary">
                          {m.writable ? 'write' : 'read'}
                          {m.allow_tasks ? ' · shell' : ''}
                        </td>
                        <td>
                          <div class="row-actions">
                            <button
                              type="button"
                              class="btn btn-sm btn-danger"
                              disabled={mutation.busy}
                              onClick={() => void onDeleteMapping(m)}
                            >
                              {t('delete')}
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <form class="panel" onSubmit={onAddMapping}>
              <div class="panel-header">
                <h3 class="panel-title">{t('poolsAddMapping')}</h3>
              </div>
              <div class="panel-body form-stack">
                <div class="field">
                  <label>Runner</label>
                  <select
                    class="select"
                    value={newMapDevice}
                    onChange={(e) => setNewMapDevice((e.currentTarget as HTMLSelectElement).value)}
                  >
                    <option value="">— Runner —</option>
                    {devices.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div class="field">
                  <label>路徑</label>
                  <input
                    class="input mono"
                    required
                    value={newMapPath}
                    onInput={(e) => setNewMapPath((e.currentTarget as HTMLInputElement).value)}
                  />
                </div>
                <label class="check-row">
                  <input
                    type="checkbox"
                    checked={newMapConfirm}
                    onChange={(e) =>
                      setNewMapConfirm((e.currentTarget as HTMLInputElement).checked)
                    }
                  />
                  <span>{t('poolsConfirmSameStorage')}</span>
                </label>
                <div>
                  <button
                    type="submit"
                    class="btn btn-primary btn-sm"
                    disabled={
                      mutation.busy || !newMapDevice || !newMapPath.trim() || !newMapConfirm
                    }
                  >
                    {t('poolsAddMapping')}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </Drawer>
      )}
    </div>
  );
}
