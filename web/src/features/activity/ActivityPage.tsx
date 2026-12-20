import { useEffect, useState } from 'preact/hooks';
import { activityApi } from '../../domains/api';
import { useI18n } from '../../i18n';
import { useSession } from '../../core/session';
import { useSafeMutation } from '../../core/mutations';
import { Drawer, MutationAlert, StatusDot, formatTime } from '../../ui/components';

type SubTab = 'calls' | 'conversations' | 'audit';

export function ActivityPage() {
  const { t } = useI18n();
  const { toast, revision } = useSession();
  const [subTab, setSubTab] = useState<SubTab>('calls');
  const [search, setSearch] = useState('');
  const [calls, setCalls] = useState<Array<Record<string, unknown>>>([]);
  const [conversations, setConversations] = useState<Array<Record<string, unknown>>>([]);
  const [auditEvents, setAuditEvents] = useState<Array<Record<string, unknown>>>([]);
  const [loading, setLoading] = useState(true);
  const [detail, setDetail] = useState<Record<string, unknown> | null>(null);
  const [detailTitle, setDetailTitle] = useState('');
  const mutation = useSafeMutation();

  const load = async () => {
    setLoading(true);
    try {
      const q = search.trim() ? `q=${encodeURIComponent(search.trim())}` : '';
      if (subTab === 'calls') {
        const res = await activityApi.callLog(q);
        setCalls(res.items || []);
      } else if (subTab === 'conversations') {
        const res = await activityApi.conversations(
          search.trim() ? `query=${encodeURIComponent(search.trim())}` : '',
        );
        setConversations(res.conversations || []);
      } else {
        const res = await activityApi.audit(q);
        setAuditEvents(res.events || []);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [subTab, revision]);

  const inspectCall = async (item: Record<string, unknown>) => {
    const id = String(item.id || item.operation_id || '');
    if (!id) return;
    setDetailTitle(`${t('activityOperationTrace')} — ${id.slice(0, 12)}`);
    try {
      const res = await activityApi.callLogDetail(id);
      setDetail(res);
    } catch {
      setDetail(item);
    }
  };

  const stateTone = (s: string): 'ok' | 'warn' | 'danger' | 'accent' | 'muted' => {
    if (s === 'succeeded' || s === 'ok' || s === 'complete') return 'ok';
    if (s === 'failed' || s === 'error' || s === 'denied') return 'danger';
    if (s === 'needs_review' || s === 'reconnecting') return 'warn';
    if (s === 'running' || s === 'queued') return 'accent';
    return 'muted';
  };

  return (
    <div class="form-stack">
      <div class="page-header">
        <div>
          <h1 class="page-title">{t('activityTitle')}</h1>
          <p class="page-subtitle">{t('activitySubtitle')}</p>
        </div>
        <div class="page-actions">
          <input
            class="input"
            style={{ width: '220px' }}
            placeholder={t('search')}
            value={search}
            onInput={(e) => setSearch((e.currentTarget as HTMLInputElement).value)}
            onKeyDown={(e) => e.key === 'Enter' && void load()}
          />
          <button type="button" class="btn btn-sm" onClick={() => void load()}>
            {t('refresh')}
          </button>
          {subTab === 'audit' && (
            <a class="btn btn-sm" href="/api/audit-export" download="codepier-audit.csv">
              {t('activityExportCsv')}
            </a>
          )}
        </div>
      </div>

      <nav class="tabs" role="tablist">
        <button
          type="button"
          class={`tab ${subTab === 'calls' ? 'active' : ''}`}
          onClick={() => setSubTab('calls')}
        >
          {t('activityTabCalls')}
        </button>
        <button
          type="button"
          class={`tab ${subTab === 'conversations' ? 'active' : ''}`}
          onClick={() => setSubTab('conversations')}
        >
          {t('activityTabConversations')}
        </button>
        <button
          type="button"
          class={`tab ${subTab === 'audit' ? 'active' : ''}`}
          onClick={() => setSubTab('audit')}
        >
          {t('activityTabAudit')}
        </button>
      </nav>

      <MutationAlert state={mutation} />

      <div class="panel">
        <div class="table-wrap">
          {loading ? (
            <div class="empty-state">{t('loading')}</div>
          ) : subTab === 'calls' ? (
            calls.length === 0 ? (
              <div class="empty-state">{t('noData')}</div>
            ) : (
              <table class="data-table">
                <thead>
                  <tr>
                    <th>工具 / 動作</th>
                    <th>來源</th>
                    <th>狀態</th>
                    <th>時間</th>
                    <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                  </tr>
                </thead>
                <tbody>
                  {calls.map((c, idx) => (
                    <tr key={String(c.id || idx)}>
                      <td>
                        <strong class="mono">{String(c.tool || c.method || '—')}</strong>
                        <div class="muted" style={{ fontSize: '12px' }}>
                          {String(c.actor || '')}
                        </div>
                      </td>
                      <td class="mono muted">{String(c.source || c.project_alias || '—')}</td>
                      <td>
                        <StatusDot
                          tone={stateTone(String(c.state || c.status || ''))}
                          label={String(c.state || c.status || '—')}
                        />
                      </td>
                      <td class="tabular muted">{formatTime(Number(c.created || c.at || 0))}</td>
                      <td style={{ textAlign: 'right' }}>
                        <button
                          type="button"
                          class="btn btn-sm"
                          onClick={() => void inspectCall(c)}
                        >
                          {t('viewDetail')}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          ) : subTab === 'conversations' ? (
            conversations.length === 0 ? (
              <div class="empty-state">{t('noData')}</div>
            ) : (
              <table class="data-table">
                <thead>
                  <tr>
                    <th>平台 / 識別碼</th>
                    <th>標籤</th>
                    <th>最近活動</th>
                  </tr>
                </thead>
                <tbody>
                  {conversations.map((cv) => (
                    <tr key={String(cv.id)}>
                      <td>
                        <strong class="mono">{String(cv.platform || '—')}</strong>
                        <div class="mono muted" style={{ fontSize: '12px' }}>
                          {String(cv.conversation_identifier || cv.id)}
                        </div>
                      </td>
                      <td>{String(cv.label || '—')}</td>
                      <td class="tabular muted">{formatTime(Number(cv.last_activity || 0))}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          ) : auditEvents.length === 0 ? (
            <div class="empty-state">{t('noData')}</div>
          ) : (
            <table class="data-table">
              <thead>
                <tr>
                  <th>事件</th>
                  <th>操作者</th>
                  <th>目標</th>
                  <th>狀態</th>
                  <th>時間</th>
                </tr>
              </thead>
              <tbody>
                {auditEvents.map((ev, idx) => (
                  <tr key={String(ev.id || idx)}>
                    <td class="mono">{String(ev.action || '—')}</td>
                    <td class="mono muted">{String(ev.actor || '—')}</td>
                    <td class="mono muted">{String(ev.target || '—')}</td>
                    <td>
                      <StatusDot
                        tone={stateTone(String(ev.status || ''))}
                        label={String(ev.status || '—')}
                      />
                    </td>
                    <td class="tabular muted">{formatTime(Number(ev.at || 0))}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {detail && (
        <Drawer title={detailTitle} onClose={() => setDetail(null)}>
          <div class="form-stack">
            {detail.state === 'needs_review' && typeof detail.id === 'string' && (
              <div class="callout warn">
                <span>
                  此操作處於 needs_review 狀態並持有來源鎖。請先確認遠端工作已停止，再手動釋放。
                </span>
                <div>
                  <button
                    type="button"
                    class="btn btn-sm btn-danger"
                    disabled={mutation.busy}
                    onClick={async () => {
                      const ok = await mutation.run(() =>
                        activityApi.releaseSourceHold(String(detail.id)),
                      );
                      if (ok) {
                        toast(t('activityReleaseHold'), 'ok');
                        setDetail(null);
                        await load();
                      }
                    }}
                  >
                    {t('activityReleaseHold')}
                  </button>
                </div>
              </div>
            )}
            <pre class="code-block">{JSON.stringify(detail, null, 2)}</pre>
          </div>
        </Drawer>
      )}
    </div>
  );
}
