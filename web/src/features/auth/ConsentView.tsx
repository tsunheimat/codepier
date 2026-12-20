import { useEffect, useState } from 'preact/hooks';
import { authApi, type AccessProfile, type OAuthRequestInfo } from '../../domains/api';
import { ApiError } from '../../core/http';
import { useI18n } from '../../i18n';

export function ConsentView({ requestId }: { requestId: string }) {
  const { t } = useI18n();
  const [info, setInfo] = useState<OAuthRequestInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // 2-step Workspace -> Profile consent state
  const [selectedSpaceId, setSelectedSpaceId] = useState('');
  const [selectionVersion, setSelectionVersion] = useState(1);
  const [profiles, setProfiles] = useState<AccessProfile[]>([]);
  const [selectedProfileId, setSelectedProfileId] = useState('');
  const [consentMode, setConsentMode] = useState<'fixed' | 'live'>('fixed');
  const [confirmLive, setConfirmLive] = useState(false);
  const [confirmExternalMcp, setConfirmExternalMcp] = useState(false);
  const [confirmAdmin, setConfirmAdmin] = useState(false);

  useEffect(() => {
    setLoading(true);
    setError(null);
    authApi
      .oauthRequest(requestId)
      .then((data) => {
        setInfo(data);
        setSelectionVersion(data.selection_version);
        if (data.selected_space_id) {
          setSelectedSpaceId(data.selected_space_id);
        }
      })
      .catch((err) => {
        setError(err instanceof ApiError ? err.message : String(err));
      })
      .finally(() => setLoading(false));
  }, [requestId]);

  const onSelectSpace = async (spaceId: string) => {
    setSelectedSpaceId(spaceId);
    setSelectedProfileId('');
    setProfiles([]);
    setError(null);
    if (!spaceId) return;
    setBusy(true);
    try {
      const res = await authApi.oauthSelectSpace(requestId, spaceId, selectionVersion);
      setSelectionVersion(res.selection_version);
      setProfiles(res.profiles || []);
      if (res.profiles?.length === 1) {
        setSelectedProfileId(res.profiles[0].id);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const selectedProfile = profiles.find((p) => p.id === selectedProfileId) || null;
  const hasGatewayRules = Boolean(selectedProfile?.policy?.connector_rules?.length);

  const onDecide = async (allow: boolean) => {
    if (!info) return;
    setError(null);
    setBusy(true);
    try {
      const body: Record<string, unknown> = {
        allow,
        selection_version: selectionVersion,
      };
      if (allow) {
        if (info.kind === 'admin') {
          body.confirm_admin_access = confirmAdmin;
        } else {
          body.space_id = selectedSpaceId;
          body.profile_id = selectedProfileId;
          body.profile_version = selectedProfile?.version;
          body.consent_mode = consentMode;
          body.confirm_live_profile = consentMode === 'live' ? confirmLive : false;
          body.confirm_external_mcp = hasGatewayRules ? confirmExternalMcp : false;
        }
      }
      const res = await authApi.oauthDecide(requestId, body);
      if (res.redirect) {
        window.location.assign(res.redirect);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
      setBusy(false);
    }
  };

  if (loading) {
    return (
      <div class="auth-page">
        <div class="auth-card wide">
          <p class="muted">{t('loading')}</p>
        </div>
      </div>
    );
  }

  if (!info) {
    return (
      <div class="auth-page">
        <div class="auth-card wide">
          <div class="callout danger">{error || 'Invalid or expired authorization request.'}</div>
          <div>
            <a class="btn" href="/#spaces">
              {t('back')}
            </a>
          </div>
        </div>
      </div>
    );
  }

  const isAdmin = info.kind === 'admin';
  const canAllow = isAdmin
    ? confirmAdmin && info.instance_admin
    : Boolean(selectedSpaceId && selectedProfile && (consentMode === 'fixed' || confirmLive));

  return (
    <div class="auth-page">
      <div class="auth-card wide" data-oauth-consent>
        <div>
          <h1 class="page-title">{isAdmin ? t('consentAdminTitle') : t('consentTitle')}</h1>
          <p class="page-subtitle">{isAdmin ? t('consentAdminSubtitle') : t('consentSubtitle')}</p>
        </div>

        <div class="panel">
          <div class="panel-body form-stack" style={{ gap: '8px', fontSize: '13px' }}>
            <div class="space-between">
              <span class="muted">{t('consentClient')}</span>
              <span class="mono">{info.client_name || info.client_id}</span>
            </div>
            <div class="space-between">
              <span class="muted">{t('consentResource')}</span>
              <span class="mono">{info.resource}</span>
            </div>
            <div class="space-between">
              <span class="muted">{t('consentRedirect')}</span>
              <span
                class="mono"
                style={{ maxWidth: '340px', overflow: 'hidden', textOverflow: 'ellipsis' }}
              >
                {info.redirect_uri}
              </span>
            </div>
          </div>
        </div>

        {error && (
          <div class="callout danger" role="alert">
            {error}
          </div>
        )}

        {isAdmin ? (
          <div class="form-stack">
            {!info.instance_admin && (
              <div class="callout danger">此帳號不是實例管理員，無法授權 /admin/mcp。</div>
            )}
            <label class="check-row">
              <input
                type="checkbox"
                name="confirm_admin_access"
                checked={confirmAdmin}
                disabled={!info.instance_admin || busy}
                onChange={(e) => setConfirmAdmin((e.currentTarget as HTMLInputElement).checked)}
              />
              <span>{t('consentConfirmAdmin')}</span>
            </label>
          </div>
        ) : (
          <div class="form-stack">
            <div class="field">
              <label for="consent-space">{t('consentStep1')}</label>
              <select
                id="consent-space"
                name="consent_space"
                class="select"
                value={selectedSpaceId}
                disabled={busy}
                onChange={(e) => void onSelectSpace((e.currentTarget as HTMLSelectElement).value)}
              >
                <option value="">{t('consentChooseSpace')}</option>
                {info.spaces.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.label} ({s.kind})
                  </option>
                ))}
              </select>
            </div>

            <div class="field">
              <label for="consent-profile">{t('consentStep2')}</label>
              <select
                id="consent-profile"
                name="consent_profile"
                class="select"
                value={selectedProfileId}
                disabled={!selectedSpaceId || busy}
                onChange={(e) => setSelectedProfileId((e.currentTarget as HTMLSelectElement).value)}
              >
                <option value="">
                  {!selectedSpaceId
                    ? t('consentChooseProfile')
                    : profiles.length === 0
                      ? t('consentNoProfiles')
                      : t('consentSelectProfile')}
                </option>
                {profiles.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label} (v{p.version} · {p.builtin_tools})
                  </option>
                ))}
              </select>
            </div>

            <div class="field">
              <label for="consent-mode">{t('consentMode')}</label>
              <select
                id="consent-mode"
                name="consent_mode"
                class="select"
                value={consentMode}
                disabled={!selectedSpaceId || busy}
                onChange={(e) => {
                  const val = (e.currentTarget as HTMLSelectElement).value as 'fixed' | 'live';
                  setConsentMode(val);
                  if (val !== 'live') setConfirmLive(false);
                }}
              >
                <option value="fixed">{t('consentModeFixed')}</option>
                <option value="live">{t('consentModeLive')}</option>
              </select>
            </div>

            {consentMode === 'live' && (
              <label class="check-row">
                <input
                  type="checkbox"
                  name="confirm_live_profile"
                  checked={confirmLive}
                  disabled={busy}
                  onChange={(e) => setConfirmLive((e.currentTarget as HTMLInputElement).checked)}
                />
                <span>{t('consentConfirmLive')}</span>
              </label>
            )}

            {hasGatewayRules && (
              <label class="check-row">
                <input
                  type="checkbox"
                  name="confirm_external_mcp"
                  checked={confirmExternalMcp}
                  disabled={busy}
                  onChange={(e) =>
                    setConfirmExternalMcp((e.currentTarget as HTMLInputElement).checked)
                  }
                />
                <span>{t('consentConfirmExternalMcp')}</span>
              </label>
            )}
          </div>
        )}

        <div class="space-between" style={{ paddingTop: '8px' }}>
          <button
            type="button"
            class="btn"
            data-consent-deny
            disabled={busy}
            onClick={() => void onDecide(false)}
          >
            {t('consentDeny')}
          </button>
          <button
            type="button"
            class="btn btn-primary"
            data-consent-allow
            disabled={busy || !canAllow}
            onClick={() => void onDecide(true)}
          >
            {busy ? t('loading') : t('consentAllow')}
          </button>
        </div>
      </div>
    </div>
  );
}
