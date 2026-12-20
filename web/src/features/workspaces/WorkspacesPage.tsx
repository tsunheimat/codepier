import { useEffect, useState } from 'preact/hooks';
import { spacesApi, type WorkspaceDetail } from '../../domains/api';
import { useI18n } from '../../i18n';
import { useSession } from '../../core/session';
import { useSafeMutation } from '../../core/mutations';
import { Modal, MutationAlert, StatusDot } from '../../ui/components';
import { navigate } from '../../core/router';

export function WorkspacesPage() {
  const { t } = useI18n();
  const { refreshSession, toast, revision } = useSession();
  const [spaces, setSpaces] = useState<WorkspaceDetail[]>([]);
  const [loading, setLoading] = useState(true);
  const [createOpen, setCreateOpen] = useState(false);
  const [newLabel, setNewLabel] = useState('');
  const [inviteOpen, setInviteOpen] = useState(false);
  const [inviteCode, setInviteCode] = useState('');
  const mutation = useSafeMutation();

  const load = async () => {
    try {
      const res = await spacesApi.list();
      setSpaces(res.spaces || []);
    } catch {
      // handled
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [revision]);

  const onCreate = async (e: Event) => {
    e.preventDefault();
    const res = await mutation.run((key) => spacesApi.create(newLabel.trim(), key));
    if (res) {
      toast(`${t('create')}：${res.label}`, 'ok');
      setCreateOpen(false);
      setNewLabel('');
      await refreshSession();
      await load();
      navigate(`#spaces/${encodeURIComponent(res.id)}/projects`);
    }
  };

  const onAcceptInvite = async (e: Event) => {
    e.preventDefault();
    const res = await mutation.run(() => spacesApi.acceptInvite(inviteCode.trim()));
    if (res) {
      toast(t('invitesAcceptSubmit'), 'ok');
      setInviteOpen(false);
      setInviteCode('');
      await refreshSession();
      await load();
    }
  };

  const onToggleActive = async (space: WorkspaceDetail) => {
    const active = Boolean(space.active);
    const res = await mutation.run((key) =>
      active
        ? spacesApi.update(space.id, {
            label: space.label,
            active: false,
            expected_version: space.version,
            idempotency_key: key,
          })
        : spacesApi.restore(space.id, {
            label: space.label,
            active: true,
            expected_version: space.version,
            idempotency_key: key,
          }),
    );
    if (res) {
      toast(space.label, 'ok');
      await load();
    }
  };

  return (
    <div id="workspace-page" class="form-stack">
      <div class="page-header">
        <div>
          <h1 class="page-title">{t('spacesTitle')}</h1>
          <p class="page-subtitle">{t('spacesSubtitle')}</p>
        </div>
        <div class="page-actions">
          <button
            type="button"
            class="btn"
            onClick={() => {
              mutation.reset();
              setInviteOpen(true);
            }}
          >
            {t('invitesAcceptTitle')}
          </button>
          <button
            type="button"
            class="btn btn-primary"
            data-create-space
            onClick={() => {
              mutation.reset();
              setCreateOpen(true);
            }}
          >
            {t('spacesCreate')}
          </button>
        </div>
      </div>

      <MutationAlert state={mutation} />

      <div class="panel">
        <div class="table-wrap">
          {loading ? (
            <div class="empty-state">{t('loading')}</div>
          ) : spaces.length === 0 ? (
            <div class="empty-state">{t('noData')}</div>
          ) : (
            <table class="data-table">
              <thead>
                <tr>
                  <th>{t('name')}</th>
                  <th>類型</th>
                  <th>{t('status')}</th>
                  <th>{t('version')}</th>
                  <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                </tr>
              </thead>
              <tbody>
                {spaces.map((s) => {
                  const active = Boolean(s.active);
                  return (
                    <tr key={s.id}>
                      <td>
                        <a
                          href={`#spaces/${encodeURIComponent(s.id)}/projects`}
                          style={{ fontWeight: 600 }}
                        >
                          {s.label}
                        </a>
                        <div class="mono muted" style={{ fontSize: '12px' }}>
                          {s.id}
                        </div>
                      </td>
                      <td>
                        <span class="secondary">
                          {s.kind === 'personal'
                            ? t('spacesKindPersonal')
                            : t('spacesKindWorkspace')}
                        </span>
                      </td>
                      <td>
                        <StatusDot
                          tone={active ? 'ok' : 'muted'}
                          label={active ? t('enabled') : t('disabled')}
                        />
                      </td>
                      <td class="mono muted">v{s.version}</td>
                      <td>
                        <div class="row-actions">
                          <a
                            class="btn btn-sm btn-primary"
                            href={`#spaces/${encodeURIComponent(s.id)}/projects`}
                          >
                            {t('spacesOpen')}
                          </a>
                          {s.kind !== 'personal' && (
                            <button
                              type="button"
                              class="btn btn-sm"
                              disabled={mutation.busy}
                              onClick={() => void onToggleActive(s)}
                            >
                              {active ? t('spacesArchive') : t('spacesRestore')}
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {createOpen && (
        <Modal
          title={t('spacesCreate')}
          onClose={() => setCreateOpen(false)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setCreateOpen(false)}>
                {t('cancel')}
              </button>
              <button
                type="submit"
                form="create-space-form"
                class="btn btn-primary"
                disabled={mutation.busy || mutation.uncertain || !newLabel.trim()}
              >
                {mutation.busy ? t('saving') : t('create')}
              </button>
            </>
          }
        >
          <form id="create-space-form" class="form-stack" onSubmit={onCreate}>
            <MutationAlert state={mutation} />
            <div class="field">
              <label for="new-space-label">{t('spacesNewLabel')}</label>
              <input
                id="new-space-label"
                class="input"
                type="text"
                required
                maxLength={100}
                value={newLabel}
                onInput={(e) => setNewLabel((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
          </form>
        </Modal>
      )}

      {inviteOpen && (
        <Modal
          title={t('invitesAcceptTitle')}
          onClose={() => setInviteOpen(false)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setInviteOpen(false)}>
                {t('cancel')}
              </button>
              <button
                type="submit"
                form="accept-invite-form"
                class="btn btn-primary"
                disabled={mutation.busy || !inviteCode.trim()}
              >
                {t('invitesAcceptSubmit')}
              </button>
            </>
          }
        >
          <form id="accept-invite-form" class="form-stack" onSubmit={onAcceptInvite}>
            <MutationAlert state={mutation} />
            <div class="field">
              <label for="invite-code">{t('invitesAcceptPlaceholder')}</label>
              <input
                id="invite-code"
                class="input mono"
                type="text"
                required
                value={inviteCode}
                onInput={(e) => setInviteCode((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}
