import { useEffect, useState } from 'preact/hooks';
import { vpsApi, type VpsInventoryItem } from '../../domains/api';
import { useI18n } from '../../i18n';
import { useSession } from '../../core/session';
import { useSafeMutation } from '../../core/mutations';
import { Modal, MutationAlert, StatusDot, formatTime } from '../../ui/components';

export function VpsPage() {
  const { t } = useI18n();
  const { toast, revision } = useSession();
  const [items, setItems] = useState<VpsInventoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<VpsInventoryItem | null>(null);
  const [editName, setEditName] = useState('');
  const [editDesc, setEditDesc] = useState('');
  const [editEnabled, setEditEnabled] = useState(true);
  const mutation = useSafeMutation();

  const load = async () => {
    try {
      const res = await vpsApi.list();
      setItems(res.vps || []);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [revision]);

  const onSave = async (e: Event) => {
    e.preventDefault();
    if (!editing) return;
    const ok = await mutation.run((key) =>
      vpsApi.update(editing.id, {
        name: editName.trim(),
        description: editDesc,
        enabled: editEnabled,
        expected_version: editing.version,
        idempotency_key: key,
      }),
    );
    if (ok) {
      toast(t('save'), 'ok');
      setEditing(null);
      await load();
    }
  };

  const onDelete = async (item: VpsInventoryItem) => {
    const ok = await mutation.run(() => vpsApi.remove(item.id, item.version));
    if (ok) {
      toast(`${t('delete')}：${item.name}`, 'ok');
      await load();
    }
  };

  const statusTone = (status: string): 'ok' | 'warn' | 'danger' | 'muted' => {
    if (status === 'verified' || status === 'configured') return 'ok';
    if (status === 'error' || status === 'withdrawn') return 'danger';
    if (status === 'runner_offline') return 'warn';
    return 'muted';
  };

  return (
    <div class="form-stack">
      <div class="page-header">
        <div>
          <h1 class="page-title">{t('vpsTitle')}</h1>
          <p class="page-subtitle">{t('vpsSubtitle')}</p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-sm" onClick={() => void load()}>
            {t('refresh')}
          </button>
        </div>
      </div>

      <MutationAlert state={mutation} />

      <div class="panel">
        <div class="table-wrap">
          {loading ? (
            <div class="empty-state">{t('loading')}</div>
          ) : items.length === 0 ? (
            <div class="empty-state">{t('vpsEmpty')}</div>
          ) : (
            <table class="data-table">
              <thead>
                <tr>
                  <th>{t('name')} / Alias</th>
                  <th>Runner</th>
                  <th>指紋 (Fingerprint)</th>
                  <th>{t('status')}</th>
                  <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <strong>{item.name}</strong>
                      <div class="mono muted" style={{ fontSize: '12px' }}>
                        {item.host_alias}
                      </div>
                    </td>
                    <td>
                      <span>{item.runner_device_name || item.runner_device_id}</span>
                      <div class="muted" style={{ fontSize: '12px' }}>
                        {formatTime(item.observed_at)}
                      </div>
                    </td>
                    <td class="mono muted" style={{ fontSize: '12px' }}>
                      {item.target_fingerprint ? item.target_fingerprint.slice(0, 16) + '…' : '—'}
                    </td>
                    <td>
                      <StatusDot
                        tone={item.enabled ? statusTone(item.source_status) : 'muted'}
                        label={item.enabled ? item.source_status : t('disabled')}
                      />
                    </td>
                    <td>
                      <div class="row-actions">
                        <button
                          type="button"
                          class="btn btn-sm"
                          onClick={() => {
                            mutation.reset();
                            setEditing(item);
                            setEditName(item.name);
                            setEditDesc(item.description || '');
                            setEditEnabled(Boolean(item.enabled));
                          }}
                        >
                          {t('edit')}
                        </button>
                        <button
                          type="button"
                          class="btn btn-sm btn-danger"
                          disabled={mutation.busy}
                          onClick={() => void onDelete(item)}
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

      {editing && (
        <Modal
          title={`${t('edit')}：${editing.name}`}
          onClose={() => setEditing(null)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setEditing(null)}>
                {t('cancel')}
              </button>
              <button
                type="submit"
                form="vps-edit-form"
                class="btn btn-primary"
                disabled={mutation.busy}
              >
                {t('save')}
              </button>
            </>
          }
        >
          <form id="vps-edit-form" class="form-stack" onSubmit={onSave}>
            <MutationAlert state={mutation} />
            <div class="field">
              <label>{t('name')}</label>
              <input
                class="input"
                required
                value={editName}
                onInput={(e) => setEditName((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <div class="field">
              <label>{t('description')}</label>
              <input
                class="input"
                value={editDesc}
                onInput={(e) => setEditDesc((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <label class="check-row">
              <input
                type="checkbox"
                checked={editEnabled}
                onChange={(e) => setEditEnabled((e.currentTarget as HTMLInputElement).checked)}
              />
              <span>{t('enabled')}</span>
            </label>
          </form>
        </Modal>
      )}
    </div>
  );
}
