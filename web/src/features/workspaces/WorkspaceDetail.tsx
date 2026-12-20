import { useEffect, useState } from 'preact/hooks';
import {
  devicesApi,
  poolsApi,
  settingsApi,
  spacesApi,
  type AccessPolicy,
  type AccessProfile,
  type ClientConnection,
  type DeviceItem,
  type ProjectItem,
  type SpaceSource,
  type SpaceVpsBinding,
  type StoragePool,
  type VpsInventoryItem,
  type WorkspaceDetail as WorkspaceDetailModel,
} from '../../domains/api';
import type { WorkspaceTab } from '../../core/router';
import { navigate } from '../../core/router';
import { useI18n } from '../../i18n';
import { useSession } from '../../core/session';
import { useSafeMutation } from '../../core/mutations';
import { CopyBar, Drawer, Modal, MutationAlert, StatusDot, formatTime } from '../../ui/components';
import { PolicyEditor } from '../../ui/PolicyEditor';

export function WorkspaceDetail({ spaceId, tab }: { spaceId: string; tab: WorkspaceTab }) {
  const { t } = useI18n();
  const { toast, revision } = useSession();
  const [space, setSpace] = useState<WorkspaceDetailModel | null>(null);
  const [mcpUrl, setMcpUrl] = useState('');
  const [sources, setSources] = useState<SpaceSource[]>([]);
  const [projects, setProjects] = useState<ProjectItem[]>([]);
  const [profiles, setProfiles] = useState<AccessProfile[]>([]);
  const [connections, setConnections] = useState<ClientConnection[]>([]);
  const [vpsBindings, setVpsBindings] = useState<SpaceVpsBinding[]>([]);
  const [members, setMembers] = useState<Array<Record<string, unknown>>>([]);
  const [invites, setInvites] = useState<Array<Record<string, unknown>>>([]);
  const [gateway, setGateway] = useState<{
    connectors: Array<Record<string, unknown>>;
    accounts: Array<Record<string, unknown>>;
    bindings: Array<Record<string, unknown>>;
  }>({ connectors: [], accounts: [], bindings: [] });
  const [pluginsCatalog, setPluginsCatalog] = useState<Array<Record<string, unknown>>>([]);
  const [externalIntegrations, setExternalIntegrations] = useState<Array<Record<string, unknown>>>(
    [],
  );
  const [deviceSel, setDeviceSel] = useState<{
    revision: string;
    selected: Array<{ device_id: string; alias: string }>;
    available: Array<{ id: string; name: string; online: boolean }>;
  } | null>(null);
  const [vpsSel, setVpsSel] = useState<{
    revision: string;
    items: Array<Record<string, unknown>>;
    available: VpsInventoryItem[];
  } | null>(null);
  const [execution, setExecution] = useState<{
    settings: { hooks: unknown[]; tests: unknown[] };
    version: number;
    routes?: Array<Record<string, unknown>>;
  } | null>(null);
  const [pools, setPools] = useState<StoragePool[]>([]);
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [loading, setLoading] = useState(true);

  const mutation = useSafeMutation();

  // ---- Modals & Drawers ----
  const [addSourceOpen, setAddSourceOpen] = useState(false);
  const [sourceCreateMode, setSourceCreateMode] = useState<'single' | 'import'>('single');
  const [srcName, setSrcName] = useState('');
  const [srcPoolId, setSrcPoolId] = useState('');
  const [srcDeviceId, setSrcDeviceId] = useState('');
  const [srcDevicePath, setSrcDevicePath] = useState('');
  const [srcSubpath, setSrcSubpath] = useState('.');
  const [srcMode, setSrcMode] = useState<'read' | 'write'>('write');
  const [srcAllowTasks, setSrcAllowTasks] = useState(true);

  const [browseSource, setBrowseSource] = useState<SpaceSource | null>(null);
  const [browsePath, setBrowsePath] = useState('.');
  const [browseEntries, setBrowseEntries] = useState<Array<{ path: string; type: string }>>([]);

  const [projectOpen, setProjectOpen] = useState(false);
  const [editingProject, setEditingProject] = useState<ProjectItem | null>(null);
  const [projAlias, setProjAlias] = useState('');
  const [projSourceId, setProjSourceId] = useState('');
  const [projSubpath, setProjSubpath] = useState('.');
  const [projDesc, setProjDesc] = useState('');
  const [projVpsIds, setProjVpsIds] = useState<string[]>([]);

  const [profileDrawerOpen, setProfileDrawerOpen] = useState(false);
  const [editingProfile, setEditingProfile] = useState<AccessProfile | null>(null);
  const [profLabel, setProfLabel] = useState('');
  const [profBuiltin, setProfBuiltin] = useState<'all' | 'compact'>('all');
  const [profDescMode, setProfDescMode] = useState<'full' | 'short'>('full');
  const [profEnabled, setProfEnabled] = useState(true);
  const [profPolicy, setProfPolicy] = useState<AccessPolicy>({});

  const [patOpen, setPatOpen] = useState(false);
  const [patName, setPatName] = useState('');
  const [patProfileId, setPatProfileId] = useState('');
  const [patMode, setPatMode] = useState<'fixed' | 'live'>('fixed');
  const [patConfirmLive, setPatConfirmLive] = useState(false);
  const [patConfirmMcp, setPatConfirmMcp] = useState(false);
  const [patDays, setPatDays] = useState(90);
  const [mintedToken, setMintedToken] = useState<string | null>(null);

  const [execJson, setExecJson] = useState('');
  const [execPreview, setExecPreview] = useState<Array<Record<string, unknown>> | null>(null);

  const [memberDrawer, setMemberDrawer] = useState<Record<string, unknown> | null>(null);
  const [memberPolicy, setMemberPolicy] = useState<AccessPolicy>({});
  const [inviteOpen, setInviteOpen] = useState(false);
  const [inviteDays, setInviteDays] = useState(7);
  const [invitePolicy, setInvitePolicy] = useState<AccessPolicy>({});
  const [mintedInvite, setMintedInvite] = useState<string | null>(null);

  // Gateway modal states
  const [connOpen, setConnOpen] = useState(false);
  const [connLabel, setConnLabel] = useState('');
  const [connEndpoint, setConnEndpoint] = useState('');
  const [connProto, setConnProto] = useState('streamable_http');
  const [connNetworks, setConnNetworks] = useState('public');

  const [acctOpen, setAcctOpen] = useState(false);
  const [acctConnectorId, setAcctConnectorId] = useState('');
  const [acctLabel, setAcctLabel] = useState('');
  const [acctAuthType, setAcctAuthType] = useState('bearer');
  const [acctToken, setAcctToken] = useState('');
  const [acctSharing, setAcctSharing] = useState<'private' | 'space'>('space');

  const loadAll = async () => {
    try {
      const [sp, inst, srcRes, projRes, profRes, connRes, vpsRes] = await Promise.all([
        spacesApi.get(spaceId),
        settingsApi
          .instanceSettings()
          .catch(() => ({ public_url: '', mcp_url: window.location.origin + '/mcp', version: '' })),
        spacesApi.sources(spaceId).catch(() => ({ sources: [] })),
        spacesApi.projects(spaceId).catch(() => ({ projects: [] })),
        spacesApi.profiles(spaceId).catch(() => ({ profiles: [] })),
        spacesApi.connections(spaceId).catch(() => ({ connections: [] })),
        spacesApi.spaceVps(spaceId).catch(() => ({ vps: [] })),
      ]);
      setSpace(sp);
      setMcpUrl(inst.mcp_url || window.location.origin + '/mcp');
      setSources(srcRes.sources || []);
      setProjects(projRes.projects || []);
      setProfiles(profRes.profiles || []);
      setConnections(connRes.connections || []);
      setVpsBindings(vpsRes.vps || []);

      if (tab === 'projects') {
        const [pRes, dRes] = await Promise.all([
          poolsApi.list().catch(() => ({ pools: [] })),
          devicesApi.list().catch(() => ({ devices: [] })),
        ]);
        setPools(pRes.pools || []);
        setDevices(dRes.devices || []);
      } else if (tab === 'routing') {
        const [ds, vs, ex] = await Promise.all([
          spacesApi.deviceSelection(spaceId).catch(() => null),
          spacesApi.vpsSelection(spaceId).catch(() => null),
          spacesApi.spaceExecution(spaceId).catch(() => null),
        ]);
        setDeviceSel(ds);
        setVpsSel(vs);
        setExecution(ex);
        if (ex) setExecJson(JSON.stringify(ex.settings, null, 2));
      } else if (tab === 'mcp') {
        const [gw, cat, ext] = await Promise.all([
          spacesApi
            .gatewayOverview(spaceId)
            .catch(() => ({ connectors: [], accounts: [], bindings: [] })),
          spacesApi.externalPluginsCatalog().catch(() => ({ plugins: [] })),
          spacesApi.externalIntegrations(spaceId).catch(() => ({ integrations: [] })),
        ]);
        setGateway({
          connectors: gw.connectors || [],
          accounts: gw.accounts || [],
          bindings: gw.bindings || [],
        });
        setPluginsCatalog(cat.plugins || []);
        setExternalIntegrations(ext.integrations || []);
      } else if (tab === 'members') {
        const [mRes, iRes] = await Promise.all([
          spacesApi.members(spaceId).catch(() => ({ members: [] })),
          spacesApi.invites(spaceId).catch(() => ({ invites: [] })),
        ]);
        setMembers(mRes.members || []);
        setInvites(iRes.invites || []);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setLoading(true);
    void loadAll();
  }, [spaceId, tab, revision]);

  // ---- Handlers ----

  const onSaveSource = async (e: Event) => {
    e.preventDefault();
    if (sourceCreateMode === 'single') {
      // 1-step single-device StoragePool + import into workspace
      const slug =
        '/pools/' +
        (srcName
          .trim()
          .toLowerCase()
          .replace(/[^a-z0-9_-]+/g, '-')
          .replace(/^-+|-+$/g, '') || 'folder') +
        '-' +
        Date.now().toString(36).slice(-4);
      const pool = await mutation.run((key) =>
        poolsApi.create({
          name: srcName.trim(),
          abstract_base: slug,
          enabled: true,
          default_fs_device_id: srcDeviceId,
          default_shell_device_id: srcMode === 'write' && srcAllowTasks ? srcDeviceId : null,
          shell_allowed_device_ids: srcMode === 'write' && srcAllowTasks ? [srcDeviceId] : [],
          mappings: [{ device_id: srcDeviceId, path: srcDevicePath.trim(), enabled: true }],
          confirmed_same_storage: true,
          expected_version: 0,
          idempotency_key: key,
        }),
      );
      if (!pool) return;
      const imported = await mutation.run((key) =>
        spacesApi.createSource(spaceId, {
          name: srcName.trim(),
          pool_id: pool.id,
          mapping_ids: [],
          subpath: srcSubpath.trim() || '.',
          mode: srcMode,
          allow_tasks: srcMode === 'write' && srcAllowTasks,
          files: { mode: 'inherit' },
          shell: { mode: srcMode === 'write' && srcAllowTasks ? 'inherit' : 'disabled' },
          enabled: true,
          expected_version: 0,
          idempotency_key: key,
        }),
      );
      if (imported) {
        toast(`${t('sourcesAdd')}：${imported.name}`, 'ok');
        setAddSourceOpen(false);
        setSrcName('');
        setSrcDevicePath('');
        await loadAll();
      }
      return;
    }

    const res = await mutation.run((key) =>
      spacesApi.createSource(spaceId, {
        name: srcName.trim(),
        pool_id: srcPoolId,
        mapping_ids: [],
        subpath: srcSubpath.trim() || '.',
        mode: srcMode,
        allow_tasks: srcMode === 'write' && srcAllowTasks,
        files: { mode: 'inherit' },
        shell: { mode: srcMode === 'write' && srcAllowTasks ? 'inherit' : 'disabled' },
        enabled: true,
        expected_version: 0,
        idempotency_key: key,
      }),
    );
    if (res) {
      toast(`${t('sourcesAdd')}：${res.name}`, 'ok');
      setAddSourceOpen(false);
      setSrcName('');
      await loadAll();
    }
  };

  const openBrowse = async (src: SpaceSource, path = '.') => {
    setBrowseSource(src);
    setBrowsePath(path);
    setBrowseEntries([]);
    try {
      const res = await spacesApi.browseSource(spaceId, src.id, path);
      setBrowseEntries(res.entries || []);
    } catch (err) {
      toast(String(err), 'error');
    }
  };

  const onSaveProject = async (e: Event) => {
    e.preventDefault();
    const res = await mutation.run((key) =>
      editingProject
        ? spacesApi.updateProject(editingProject.id, {
            alias: projAlias.trim(),
            description: projDesc,
            source_id: projSourceId,
            subpath: projSubpath.trim() || '.',
            vps_ids: projVpsIds,
            expected_version: editingProject.version,
            idempotency_key: key,
          })
        : spacesApi.createProject(spaceId, {
            alias: projAlias.trim(),
            description: projDesc,
            source_id: projSourceId,
            subpath: projSubpath.trim() || '.',
            vps_ids: projVpsIds,
            expected_version: 0,
            idempotency_key: key,
          }),
    );
    if (res) {
      toast(`${editingProject ? t('save') : t('create')}：${res.alias}`, 'ok');
      setProjectOpen(false);
      await loadAll();
    }
  };

  const onDeleteProject = async (proj: ProjectItem) => {
    const ok = await mutation.run(() => spacesApi.deleteProject(proj.id, proj.version));
    if (ok) {
      toast(`${t('delete')}：${proj.alias}`, 'ok');
      await loadAll();
    }
  };

  const onDeleteSource = async (src: SpaceSource) => {
    const ok = await mutation.run(() => spacesApi.deleteSource(spaceId, src.id, src.version));
    if (ok) {
      toast(`${t('delete')}：${src.name}`, 'ok');
      await loadAll();
    }
  };

  const openProfileEditor = (prof: AccessProfile | null) => {
    mutation.reset();
    setEditingProfile(prof);
    setProfLabel(prof?.label || '');
    setProfBuiltin(prof?.builtin_tools || 'all');
    setProfDescMode(prof?.tool_descriptions || 'full');
    setProfEnabled(prof ? Boolean(prof.enabled) : true);
    setProfPolicy(prof?.policy || {});
    setProfileDrawerOpen(true);
  };

  const onSaveProfile = async (e: Event) => {
    e.preventDefault();
    const res = await mutation.run((key) =>
      editingProfile
        ? spacesApi.updateProfile(spaceId, editingProfile.id, {
            label: profLabel.trim(),
            policy: profPolicy,
            enabled: profEnabled,
            builtin_tools: profBuiltin,
            tool_descriptions: profDescMode,
            expected_version: editingProfile.version,
            idempotency_key: key,
          })
        : spacesApi.createProfile(spaceId, {
            label: profLabel.trim(),
            policy: profPolicy,
            enabled: profEnabled,
            builtin_tools: profBuiltin,
            tool_descriptions: profDescMode,
            idempotency_key: key,
          }),
    );
    if (res) {
      toast(`${t('save')}：${res.label}`, 'ok');
      setProfileDrawerOpen(false);
      await loadAll();
    }
  };

  const onCreatePat = async (e: Event) => {
    e.preventDefault();
    const prof = profiles.find((p) => p.id === patProfileId);
    if (!prof) return;
    const res = await mutation.run((key) =>
      spacesApi.createConnection(spaceId, {
        name: patName.trim(),
        profile_id: prof.id,
        profile_version: prof.version,
        consent_mode: patMode,
        confirm_live_profile: patMode === 'live' ? patConfirmLive : false,
        confirm_external_mcp: patConfirmMcp,
        days: patDays,
        idempotency_key: key,
      }),
    );
    if (res) {
      setMintedToken(res.token);
      await loadAll();
    }
  };

  const onRevokeConnection = async (connId: string) => {
    const ok = await mutation.run(() => spacesApi.revokeConnection(spaceId, connId));
    if (ok) {
      toast(t('connectionsRevoke'), 'ok');
      await loadAll();
    }
  };

  const onToggleSpaceDevice = async (deviceId: string, currentlySelected: boolean) => {
    if (!deviceSel) return;
    const nextItems = currentlySelected
      ? deviceSel.selected.filter((d) => d.device_id !== deviceId)
      : [...deviceSel.selected, { device_id: deviceId, alias: '' }];
    const ok = await mutation.run((key) =>
      spacesApi.saveDeviceSelection(spaceId, {
        expected_revision: deviceSel.revision,
        idempotency_key: key,
        items: nextItems.map((i) => ({ device_id: i.device_id, alias: i.alias || '' })),
      }),
    );
    if (ok) {
      toast(t('save'), 'ok');
      await loadAll();
    }
  };

  const onSaveExecution = async () => {
    if (!execution) return;
    try {
      const parsed = JSON.parse(execJson);
      const ok = await mutation.run((key) =>
        spacesApi.saveSpaceExecution(spaceId, {
          settings: parsed,
          expected_version: execution.version,
          idempotency_key: key,
        }),
      );
      if (ok) {
        toast(t('save'), 'ok');
        await loadAll();
      }
    } catch {
      toast('JSON 格式無效', 'error');
    }
  };

  const onPreviewExecution = async () => {
    if (!execution) return;
    try {
      const parsed = JSON.parse(execJson);
      const res = await spacesApi.previewSpaceExecution(spaceId, {
        settings: parsed,
        expected_version: execution.version,
      });
      setExecPreview(res.routes || []);
    } catch (err) {
      toast(String(err), 'error');
    }
  };

  const onSaveMember = async () => {
    if (!memberDrawer) return;
    const ok = await mutation.run((key) =>
      spacesApi.saveMember(spaceId, String(memberDrawer.user_id), {
        policy: memberPolicy,
        active: true,
        expected_version: Number(memberDrawer.version || 0),
        idempotency_key: key,
      }),
    );
    if (ok) {
      toast(t('save'), 'ok');
      setMemberDrawer(null);
      await loadAll();
    }
  };

  const onCreateInvite = async (e: Event) => {
    e.preventDefault();
    const res = await mutation.run(() =>
      spacesApi.createInvite(spaceId, { policy: invitePolicy, days: inviteDays }),
    );
    if (res) {
      setMintedInvite(res.invitation);
      await loadAll();
    }
  };

  const tabs: Array<{ id: WorkspaceTab; label: string }> = [
    { id: 'projects', label: t('tabProjects') },
    { id: 'access', label: t('tabAccess') },
    { id: 'routing', label: t('tabRouting') },
    { id: 'mcp', label: t('tabMcp') },
    { id: 'members', label: t('tabMembers') },
  ];

  const openDeviceRoots = (devId: string): Array<{ path: string }> => {
    const dev = devices.find((d) => d.id === devId);
    const roots = dev?.info?.roots;
    return Array.isArray(roots) ? (roots as Array<{ path: string }>) : [];
  };

  return (
    <div id="workspace-page" class="form-stack">
      <div class="breadcrumb">
        <a href="#spaces">{t('navWorkspaces')}</a>
        <span>/</span>
        <span>{space?.label || spaceId}</span>
      </div>

      <div class="page-header">
        <div>
          <h1 class="page-title">{space?.label || t('loading')}</h1>
          <p class="page-subtitle mono" style={{ fontSize: '12px' }}>
            {spaceId}
          </p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-sm" onClick={() => void loadAll()}>
            {t('refresh')}
          </button>
        </div>
      </div>

      <nav class="tabs" role="tablist">
        {tabs.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            class={`tab ${tab === item.id ? 'active' : ''}`}
            aria-selected={tab === item.id}
            onClick={() => navigate(`#spaces/${encodeURIComponent(spaceId)}/${item.id}`)}
          >
            {item.label}
          </button>
        ))}
      </nav>

      <MutationAlert state={mutation} />

      {loading && !space ? (
        <div class="panel empty-state">{t('loading')}</div>
      ) : (
        <>
          {/* TAB 1: PROJECTS & SOURCES */}
          {tab === 'projects' && (
            <div class="form-stack">
              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('sourcesTitle')}</h2>
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    data-add-source
                    onClick={() => {
                      mutation.reset();
                      setSrcDeviceId(devices[0]?.id || '');
                      setSrcPoolId(pools[0]?.id || '');
                      setAddSourceOpen(true);
                    }}
                  >
                    {t('sourcesAdd')}
                  </button>
                </div>
                <div class="table-wrap">
                  {sources.length === 0 ? (
                    <div class="empty-state">{t('sourcesEmpty')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>{t('name')}</th>
                          <th>儲存池 / 子路徑</th>
                          <th>模式</th>
                          <th>{t('status')}</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {sources.map((src) => (
                          <tr key={src.id}>
                            <td>
                              <strong>{src.name}</strong>
                              <div class="mono muted" style={{ fontSize: '12px' }}>
                                {src.id}
                              </div>
                            </td>
                            <td class="mono">
                              {src.pool_id} / {src.subpath}
                            </td>
                            <td class="secondary">
                              {src.mode === 'write' ? 'write' : 'read'}
                              {src.allow_tasks ? ' · shell' : ''}
                            </td>
                            <td>
                              <StatusDot
                                tone={src.unavailable ? 'danger' : src.enabled ? 'ok' : 'muted'}
                                label={
                                  src.unavailable
                                    ? src.unavailable.code
                                    : src.enabled
                                      ? t('enabled')
                                      : t('disabled')
                                }
                              />
                            </td>
                            <td>
                              <div class="row-actions">
                                <button
                                  type="button"
                                  class="btn btn-sm"
                                  onClick={() => void openBrowse(src)}
                                >
                                  {t('sourcesBrowse')}
                                </button>
                                <button
                                  type="button"
                                  class="btn btn-sm btn-danger"
                                  onClick={() => void onDeleteSource(src)}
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

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('projectsTitle')}</h2>
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    data-create-project
                    disabled={sources.length === 0}
                    onClick={() => {
                      mutation.reset();
                      setEditingProject(null);
                      setProjAlias('');
                      setProjSourceId(sources[0]?.id || '');
                      setProjSubpath('.');
                      setProjDesc('');
                      setProjVpsIds([]);
                      setProjectOpen(true);
                    }}
                  >
                    {t('projectsCreate')}
                  </button>
                </div>
                <div class="table-wrap">
                  {projects.length === 0 ? (
                    <div class="empty-state">{t('projectsEmpty')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>{t('projectsAlias')}</th>
                          <th>路徑 / Runner</th>
                          <th>模式</th>
                          <th>{t('status')}</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {projects.map((p) => (
                          <tr key={p.id}>
                            <td>
                              <strong>{p.alias}</strong>
                              {p.description && (
                                <div class="muted" style={{ fontSize: '12px' }}>
                                  {p.description}
                                </div>
                              )}
                            </td>
                            <td>
                              <div class="mono" style={{ fontSize: '12.5px' }}>
                                {p.root || p.subpath || '.'}
                              </div>
                              <div class="muted" style={{ fontSize: '12px' }}>
                                {p.device_name || p.device_id || '—'}
                              </div>
                            </td>
                            <td class="secondary">
                              {p.mode}
                              {p.shell_enabled ? ' · shell' : ''}
                            </td>
                            <td>
                              <StatusDot
                                tone={!p.source_bound ? 'danger' : p.online ? 'ok' : 'warn'}
                                label={
                                  !p.source_bound
                                    ? p.source_error || 'unavailable'
                                    : p.online
                                      ? t('online')
                                      : t('offline')
                                }
                              />
                            </td>
                            <td>
                              <div class="row-actions">
                                <button
                                  type="button"
                                  class="btn btn-sm"
                                  onClick={() => {
                                    mutation.reset();
                                    setEditingProject(p);
                                    setProjAlias(p.alias);
                                    setProjSourceId(p.source_id || sources[0]?.id || '');
                                    setProjSubpath(p.subpath || '.');
                                    setProjDesc(p.description || '');
                                    setProjVpsIds(p.vps_ids || []);
                                    setProjectOpen(true);
                                  }}
                                >
                                  {t('edit')}
                                </button>
                                <button
                                  type="button"
                                  class="btn btn-sm btn-danger"
                                  onClick={() => void onDeleteProject(p)}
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
            </div>
          )}

          {/* TAB 2: ACCESS PROFILES & CONNECTIONS */}
          {tab === 'access' && (
            <div class="form-stack">
              <div class="panel">
                <div class="panel-body">
                  <CopyBar value={mcpUrl} label={t('mcpEndpointLabel')} />
                </div>
              </div>

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('profilesTitle')}</h2>
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    data-create-profile
                    onClick={() => openProfileEditor(null)}
                  >
                    {t('profilesCreate')}
                  </button>
                </div>
                <div class="table-wrap">
                  {profiles.length === 0 ? (
                    <div class="empty-state">{t('profilesEmpty')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>{t('name')}</th>
                          <th>{t('profilesBuiltinTools')}</th>
                          <th>{t('profilesDescriptions')}</th>
                          <th>{t('status')}</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {profiles.map((prof) => (
                          <tr key={prof.id}>
                            <td>
                              <strong>{prof.label}</strong>
                              <div class="mono muted" style={{ fontSize: '12px' }}>
                                v{prof.version} · {prof.id}
                              </div>
                            </td>
                            <td class="mono">{prof.builtin_tools}</td>
                            <td class="mono">{prof.tool_descriptions}</td>
                            <td>
                              <StatusDot
                                tone={prof.enabled ? 'ok' : 'muted'}
                                label={prof.enabled ? t('enabled') : t('disabled')}
                              />
                            </td>
                            <td>
                              <div class="row-actions">
                                <button
                                  type="button"
                                  class="btn btn-sm"
                                  onClick={() => openProfileEditor(prof)}
                                >
                                  {t('edit')}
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

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('connectionsTitle')}</h2>
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    disabled={profiles.length === 0}
                    onClick={() => {
                      mutation.reset();
                      setMintedToken(null);
                      setPatName('');
                      setPatProfileId(profiles[0]?.id || '');
                      setPatMode('fixed');
                      setPatConfirmLive(false);
                      setPatConfirmMcp(false);
                      setPatOpen(true);
                    }}
                  >
                    {t('connectionsCreate')}
                  </button>
                </div>
                <div class="table-wrap">
                  {connections.length === 0 ? (
                    <div class="empty-state">{t('connectionsEmpty')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>{t('name')}</th>
                          <th>Profile</th>
                          <th>模式</th>
                          <th>建立時間</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {connections.map((c) => (
                          <tr key={c.id}>
                            <td>
                              <strong>{c.label}</strong>
                              <div class="mono muted" style={{ fontSize: '12px' }}>
                                {c.client_id ? `OAuth · ${c.client_id}` : 'PAT'}
                              </div>
                            </td>
                            <td>
                              {c.profile_label || c.profile_id}{' '}
                              <span class="mono muted">v{c.profile_version}</span>
                            </td>
                            <td class="mono">{c.consent_mode}</td>
                            <td class="tabular muted">{formatTime(c.created)}</td>
                            <td>
                              <div class="row-actions">
                                {!c.revoked && (
                                  <button
                                    type="button"
                                    class="btn btn-sm btn-danger"
                                    onClick={() => void onRevokeConnection(c.id)}
                                  >
                                    {t('connectionsRevoke')}
                                  </button>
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
            </div>
          )}

          {/* TAB 3: VPS & ROUTING */}
          {tab === 'routing' && (
            <div class="form-stack">
              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('workspaceDevicesTitle')}</h2>
                </div>
                <div class="table-wrap">
                  {!deviceSel || deviceSel.available.length === 0 ? (
                    <div class="empty-state">{t('noData')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>Runner</th>
                          <th>{t('status')}</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {deviceSel.available.map((d) => {
                          const isSelected = deviceSel.selected.some((s) => s.device_id === d.id);
                          return (
                            <tr key={d.id}>
                              <td>
                                <strong>{d.name}</strong>
                                <div class="mono muted" style={{ fontSize: '12px' }}>
                                  {d.id}
                                </div>
                              </td>
                              <td>
                                <StatusDot
                                  tone={d.online ? 'ok' : 'muted'}
                                  label={d.online ? t('online') : t('offline')}
                                />
                              </td>
                              <td>
                                <div class="row-actions">
                                  <button
                                    type="button"
                                    class={`btn btn-sm ${isSelected ? 'btn-danger' : 'btn-primary'}`}
                                    disabled={mutation.busy}
                                    onClick={() => void onToggleSpaceDevice(d.id, isSelected)}
                                  >
                                    {isSelected ? '移出工作空間' : '加入工作空間'}
                                  </button>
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

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('workspaceVpsTitle')}</h2>
                </div>
                <div class="table-wrap">
                  {vpsBindings.length === 0 ? (
                    <div class="empty-state">{t('noData')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>{t('name')}</th>
                          <th>SSH Alias</th>
                          <th>顯示位置</th>
                          <th>{t('status')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {vpsBindings.map((v) => (
                          <tr key={v.id}>
                            <td>
                              <strong>{v.name}</strong>
                            </td>
                            <td class="mono">{v.host_alias || v.resource_id}</td>
                            <td class="mono">{v.display_mode}</td>
                            <td>
                              <StatusDot
                                tone={v.online ? 'ok' : 'warn'}
                                label={v.online ? t('online') : t('offline')}
                              />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              </div>

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('workspaceExecutionTitle')}</h2>
                  <div class="flex-row">
                    <button
                      type="button"
                      class="btn btn-sm"
                      onClick={() => void onPreviewExecution()}
                    >
                      預覽路由
                    </button>
                    <button
                      type="button"
                      class="btn btn-sm btn-primary"
                      disabled={mutation.busy}
                      onClick={() => void onSaveExecution()}
                    >
                      {t('save')}
                    </button>
                  </div>
                </div>
                <div class="panel-body form-stack">
                  <textarea
                    class="textarea mono"
                    rows={8}
                    value={execJson}
                    onInput={(e) => setExecJson((e.currentTarget as HTMLTextAreaElement).value)}
                  />
                  {execPreview && (
                    <pre class="code-block">{JSON.stringify(execPreview, null, 2)}</pre>
                  )}
                  {vpsSel && vpsSel.available.length > 0 && (
                    <p class="field-hint">
                      全域可用 VPS：{vpsSel.available.length} 台（前往 <a href="#vps">VPS 清單</a>{' '}
                      檢視）。
                    </p>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* TAB 4: MCP GATEWAY & PLUGINS */}
          {tab === 'mcp' && (
            <div class="form-stack">
              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('gatewayConnectorsTitle')}</h2>
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    onClick={() => setConnOpen(true)}
                  >
                    新增連接器
                  </button>
                </div>
                <div class="table-wrap">
                  {gateway.connectors.length === 0 ? (
                    <div class="empty-state">{t('noData')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>{t('name')}</th>
                          <th>Endpoint</th>
                          <th>協定</th>
                          <th>{t('status')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {gateway.connectors.map((c) => (
                          <tr key={String(c.id)}>
                            <td>
                              <strong>{String(c.label)}</strong>
                            </td>
                            <td class="mono">{String(c.endpoint)}</td>
                            <td class="mono">{String(c.protocol)}</td>
                            <td>
                              <StatusDot
                                tone={c.enabled ? 'ok' : 'muted'}
                                label={c.enabled ? t('enabled') : t('disabled')}
                              />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              </div>

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('gatewayAccountsTitle')}</h2>
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    disabled={gateway.connectors.length === 0}
                    onClick={() => {
                      setAcctConnectorId(String(gateway.connectors[0]?.id || ''));
                      setAcctOpen(true);
                    }}
                  >
                    新增上游帳號
                  </button>
                </div>
                <div class="table-wrap">
                  {gateway.accounts.length === 0 ? (
                    <div class="empty-state">{t('noData')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>{t('name')}</th>
                          <th>驗證方式</th>
                          <th>共用範圍</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {gateway.accounts.map((a) => (
                          <tr key={String(a.id)}>
                            <td>
                              <strong>{String(a.label)}</strong>
                            </td>
                            <td class="mono">{String(a.auth_type || 'bearer')}</td>
                            <td class="mono">{String(a.sharing)}</td>
                            <td>
                              <div class="row-actions">
                                <button
                                  type="button"
                                  class="btn btn-sm"
                                  onClick={async () => {
                                    const ok = await mutation.run(() =>
                                      spacesApi.discoverGatewayAccount(spaceId, String(a.id)),
                                    );
                                    if (ok) {
                                      toast(t('gatewayDiscover'), 'ok');
                                      await loadAll();
                                    }
                                  }}
                                >
                                  {t('gatewayDiscover')}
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

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('gatewayBindingsTitle')}</h2>
                </div>
                <div class="table-wrap">
                  {gateway.bindings.length === 0 ? (
                    <div class="empty-state">{t('noData')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>Alias</th>
                          <th>工具數量</th>
                          <th>{t('status')}</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {gateway.bindings.map((b) => (
                          <tr key={String(b.id)}>
                            <td class="mono">{String(b.alias)}</td>
                            <td class="tabular">{Array.isArray(b.tools) ? b.tools.length : 0}</td>
                            <td>
                              <StatusDot
                                tone={b.enabled ? 'ok' : 'muted'}
                                label={b.enabled ? t('enabled') : t('disabled')}
                              />
                            </td>
                            <td>
                              <div class="row-actions">
                                <button
                                  type="button"
                                  class="btn btn-sm"
                                  onClick={async () => {
                                    await mutation.run(() =>
                                      spacesApi.toggleGatewayBinding(
                                        spaceId,
                                        String(b.id),
                                        !b.enabled,
                                        Number(b.version || 1),
                                      ),
                                    );
                                    await loadAll();
                                  }}
                                >
                                  {b.enabled ? t('disabled') : t('enabled')}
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

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('pluginsTitle')}</h2>
                  <span class="muted">已安裝插件：{pluginsCatalog.length}</span>
                </div>
                <div class="table-wrap">
                  {externalIntegrations.length === 0 ? (
                    <div class="empty-state">{t('noData')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>Alias</th>
                          <th>Plugin ID</th>
                          <th>{t('status')}</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {externalIntegrations.map((ext) => (
                          <tr key={String(ext.id)}>
                            <td class="mono">{String(ext.alias)}</td>
                            <td class="mono">{String(ext.plugin_id)}</td>
                            <td>
                              <StatusDot
                                tone={ext.enabled ? 'ok' : 'muted'}
                                label={ext.enabled ? t('enabled') : t('disabled')}
                              />
                            </td>
                            <td>
                              <div class="row-actions">
                                <button
                                  type="button"
                                  class="btn btn-sm"
                                  onClick={async () => {
                                    await mutation.run(() =>
                                      spacesApi.toggleExternalIntegration(
                                        spaceId,
                                        String(ext.id),
                                        !ext.enabled,
                                        Number(ext.version || 1),
                                      ),
                                    );
                                    await loadAll();
                                  }}
                                >
                                  {ext.enabled ? t('disabled') : t('enabled')}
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
            </div>
          )}

          {/* TAB 5: MEMBERS & INVITES */}
          {tab === 'members' && (
            <div class="form-stack">
              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('membersTitle')}</h2>
                </div>
                <div class="table-wrap">
                  {members.length === 0 ? (
                    <div class="empty-state">{t('noData')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>使用者</th>
                          <th>來源</th>
                          <th>{t('status')}</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {members.map((m) => (
                          <tr key={String(m.user_id)}>
                            <td>
                              <strong>{String(m.username || m.display_name || m.user_id)}</strong>
                            </td>
                            <td class="mono muted">{String(m.source || 'manual')}</td>
                            <td>
                              <StatusDot
                                tone={m.blocked ? 'danger' : 'ok'}
                                label={m.blocked ? '已暫停' : t('enabled')}
                              />
                            </td>
                            <td>
                              <div class="row-actions">
                                <button
                                  type="button"
                                  class="btn btn-sm"
                                  onClick={() => {
                                    mutation.reset();
                                    setMemberDrawer(m);
                                    setMemberPolicy((m.policy as AccessPolicy) || {});
                                  }}
                                >
                                  {t('membersEditPolicy')}
                                </button>
                                <button
                                  type="button"
                                  class="btn btn-sm btn-danger"
                                  onClick={async () => {
                                    await mutation.run(() =>
                                      spacesApi.suspendMember(
                                        spaceId,
                                        String(m.user_id),
                                        !m.blocked,
                                      ),
                                    );
                                    await loadAll();
                                  }}
                                >
                                  {m.blocked ? t('membersUnsuspend') : t('membersSuspend')}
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

              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('invitesTitle')}</h2>
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    onClick={() => {
                      mutation.reset();
                      setMintedInvite(null);
                      setInvitePolicy({});
                      setInviteOpen(true);
                    }}
                  >
                    {t('invitesCreate')}
                  </button>
                </div>
                <div class="table-wrap">
                  {invites.length === 0 ? (
                    <div class="empty-state">{t('noData')}</div>
                  ) : (
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>Hash</th>
                          <th>到期時間</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {invites.map((inv) => (
                          <tr key={String(inv.hash)}>
                            <td class="mono">{String(inv.hash).slice(0, 16)}…</td>
                            <td class="tabular muted">{formatTime(Number(inv.expires || 0))}</td>
                            <td>
                              <div class="row-actions">
                                <button
                                  type="button"
                                  class="btn btn-sm btn-danger"
                                  onClick={async () => {
                                    await mutation.run(() =>
                                      spacesApi.deleteInvite(spaceId, String(inv.hash)),
                                    );
                                    await loadAll();
                                  }}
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
            </div>
          )}
        </>
      )}

      {/* ---- MODALS & DRAWERS ---- */}

      {addSourceOpen && (
        <Modal
          title={t('sourcesAdd')}
          onClose={() => setAddSourceOpen(false)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setAddSourceOpen(false)}>
                {t('cancel')}
              </button>
              <button
                type="submit"
                form="add-source-form"
                class="btn btn-primary"
                disabled={mutation.busy || mutation.uncertain}
              >
                {mutation.busy ? t('saving') : t('create')}
              </button>
            </>
          }
        >
          <form id="add-source-form" class="form-stack" onSubmit={onSaveSource}>
            <MutationAlert state={mutation} />
            <div class="segmented">
              <button
                type="button"
                class={sourceCreateMode === 'single' ? 'active' : ''}
                onClick={() => setSourceCreateMode('single')}
              >
                {t('sourcesCreateSingle')}
              </button>
              <button
                type="button"
                class={sourceCreateMode === 'import' ? 'active' : ''}
                onClick={() => setSourceCreateMode('import')}
              >
                {t('sourcesImportExisting')}
              </button>
            </div>

            <div class="field">
              <label>{t('name')}</label>
              <input
                class="input"
                required
                value={srcName}
                onInput={(e) => setSrcName((e.currentTarget as HTMLInputElement).value)}
              />
            </div>

            {sourceCreateMode === 'single' ? (
              <>
                <div class="field">
                  <label>Runner</label>
                  <select
                    class="select"
                    value={srcDeviceId}
                    onChange={(e) => {
                      const id = (e.currentTarget as HTMLSelectElement).value;
                      setSrcDeviceId(id);
                      const roots = openDeviceRoots(id);
                      if (roots[0]?.path && !srcDevicePath) setSrcDevicePath(roots[0].path);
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
                  <label>本機目錄路徑</label>
                  <input
                    class="input mono"
                    required
                    value={srcDevicePath}
                    onInput={(e) => setSrcDevicePath((e.currentTarget as HTMLInputElement).value)}
                  />
                  {openDeviceRoots(srcDeviceId).length > 0 && (
                    <div class="flex-row" style={{ marginTop: '4px' }}>
                      {openDeviceRoots(srcDeviceId).map((r) => (
                        <button
                          key={r.path}
                          type="button"
                          class="btn btn-sm"
                          onClick={() => setSrcDevicePath(r.path)}
                        >
                          {r.path}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              </>
            ) : (
              <div class="field">
                <label>儲存池 (Storage Pool)</label>
                <select
                  class="select"
                  required
                  value={srcPoolId}
                  onChange={(e) => setSrcPoolId((e.currentTarget as HTMLSelectElement).value)}
                >
                  <option value="">— 選擇儲存池 —</option>
                  {pools.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} ({p.abstract_base})
                    </option>
                  ))}
                </select>
              </div>
            )}

            <div class="form-grid">
              <div class="field">
                <label>{t('projectsSubpath')}</label>
                <input
                  class="input mono"
                  value={srcSubpath}
                  onInput={(e) => setSrcSubpath((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
              <div class="field">
                <label>讀寫模式</label>
                <select
                  class="select"
                  value={srcMode}
                  onChange={(e) =>
                    setSrcMode((e.currentTarget as HTMLSelectElement).value as 'read' | 'write')
                  }
                >
                  <option value="write">{t('sourcesModeWrite')}</option>
                  <option value="read">{t('sourcesModeRead')}</option>
                </select>
              </div>
            </div>

            {srcMode === 'write' && (
              <label class="check-row">
                <input
                  type="checkbox"
                  checked={srcAllowTasks}
                  onChange={(e) => setSrcAllowTasks((e.currentTarget as HTMLInputElement).checked)}
                />
                <span>{t('sourcesAllowTasks')}</span>
              </label>
            )}
          </form>
        </Modal>
      )}

      {browseSource && (
        <Drawer
          title={`${browseSource.name} — ${browsePath}`}
          onClose={() => setBrowseSource(null)}
        >
          <div class="form-stack">
            {browsePath !== '.' && (
              <div>
                <button
                  type="button"
                  class="btn btn-sm"
                  onClick={() => {
                    const parts = browsePath.split('/').filter(Boolean);
                    parts.pop();
                    void openBrowse(browseSource, parts.length ? parts.join('/') : '.');
                  }}
                >
                  ↑ 上一層
                </button>
              </div>
            )}
            <div class="panel">
              <div class="table-wrap">
                {browseEntries.length === 0 ? (
                  <div class="empty-state">{t('noData')}</div>
                ) : (
                  <table class="data-table">
                    <tbody>
                      {browseEntries.map((entry) => (
                        <tr key={entry.path}>
                          <td class="mono">{entry.path}</td>
                          <td class="muted">{entry.type}</td>
                          <td style={{ textAlign: 'right' }}>
                            {entry.type === 'directory' && (
                              <button
                                type="button"
                                class="btn btn-sm"
                                onClick={() => void openBrowse(browseSource, entry.path)}
                              >
                                開啟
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
          </div>
        </Drawer>
      )}

      {projectOpen && (
        <Modal
          title={editingProject ? `${t('edit')}：${editingProject.alias}` : t('projectsCreate')}
          onClose={() => setProjectOpen(false)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setProjectOpen(false)}>
                {t('cancel')}
              </button>
              <button
                type="submit"
                form="project-form"
                class="btn btn-primary"
                disabled={mutation.busy || mutation.uncertain}
              >
                {mutation.busy ? t('saving') : t('save')}
              </button>
            </>
          }
        >
          <form id="project-form" class="form-stack" onSubmit={onSaveProject}>
            <MutationAlert state={mutation} />
            <div class="field">
              <label>{t('projectsAlias')}</label>
              <input
                class="input mono"
                required
                value={projAlias}
                onInput={(e) => setProjAlias((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <div class="form-grid">
              <div class="field">
                <label>{t('projectsSource')}</label>
                <select
                  class="select"
                  required
                  value={projSourceId}
                  onChange={(e) => setProjSourceId((e.currentTarget as HTMLSelectElement).value)}
                >
                  {sources.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </select>
              </div>
              <div class="field">
                <label>{t('projectsSubpath')}</label>
                <input
                  class="input mono"
                  value={projSubpath}
                  onInput={(e) => setProjSubpath((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
            </div>
            <div class="field">
              <label>{t('description')}</label>
              <input
                class="input"
                value={projDesc}
                onInput={(e) => setProjDesc((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            {vpsBindings.length > 0 && (
              <div class="field">
                <label>{t('projectsLinkedVps')}</label>
                <div class="flex-row">
                  {vpsBindings.map((v) => (
                    <label key={v.id} class="check-row">
                      <input
                        type="checkbox"
                        checked={projVpsIds.includes(v.id)}
                        onChange={() =>
                          setProjVpsIds((prev) =>
                            prev.includes(v.id) ? prev.filter((x) => x !== v.id) : [...prev, v.id],
                          )
                        }
                      />
                      <span>{v.name}</span>
                    </label>
                  ))}
                </div>
              </div>
            )}
          </form>
        </Modal>
      )}

      {profileDrawerOpen && (
        <Drawer
          title={editingProfile ? `${t('edit')}：${editingProfile.label}` : t('profilesCreate')}
          onClose={() => setProfileDrawerOpen(false)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setProfileDrawerOpen(false)}>
                {t('cancel')}
              </button>
              <button
                type="submit"
                form="profile-editor-form"
                class="btn btn-primary"
                disabled={mutation.busy || mutation.uncertain || !profLabel.trim()}
              >
                {mutation.busy ? t('saving') : t('save')}
              </button>
            </>
          }
        >
          <form id="profile-editor-form" class="form-stack" onSubmit={onSaveProfile}>
            <MutationAlert state={mutation} />
            <div class="field">
              <label>{t('name')}</label>
              <input
                class="input"
                required
                value={profLabel}
                onInput={(e) => setProfLabel((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <div class="form-grid">
              <div class="field">
                <label>{t('profilesBuiltinTools')}</label>
                <select
                  class="select"
                  value={profBuiltin}
                  onChange={(e) =>
                    setProfBuiltin(
                      (e.currentTarget as HTMLSelectElement).value as 'all' | 'compact',
                    )
                  }
                >
                  <option value="all">{t('profilesBuiltinAll')}</option>
                  <option value="compact">{t('profilesBuiltinCompact')}</option>
                </select>
              </div>
              <div class="field">
                <label>{t('profilesDescriptions')}</label>
                <select
                  class="select"
                  value={profDescMode}
                  onChange={(e) =>
                    setProfDescMode(
                      (e.currentTarget as HTMLSelectElement).value as 'full' | 'short',
                    )
                  }
                >
                  <option value="full">{t('profilesDescFull')}</option>
                  <option value="short">{t('profilesDescShort')}</option>
                </select>
              </div>
            </div>
            <label class="check-row">
              <input
                type="checkbox"
                checked={profEnabled}
                onChange={(e) => setProfEnabled((e.currentTarget as HTMLInputElement).checked)}
              />
              <span>{t('enabled')}</span>
            </label>
            <PolicyEditor
              policy={profPolicy}
              onChange={setProfPolicy}
              projects={projects}
              sources={sources}
              vpsList={vpsBindings}
              bindings={gateway.bindings.map((b) => ({
                id: String(b.id),
                alias: String(b.alias),
                tools: Array.isArray(b.tools) ? (b.tools as string[]) : [],
              }))}
            />
          </form>
        </Drawer>
      )}

      {patOpen && (
        <Modal
          title={t('connectionsCreate')}
          onClose={() => {
            setMintedToken(null);
            setPatOpen(false);
          }}
          footer={
            mintedToken ? (
              <button
                type="button"
                class="btn btn-primary"
                onClick={() => {
                  setMintedToken(null);
                  setPatOpen(false);
                }}
              >
                {t('close')}
              </button>
            ) : (
              <>
                <button type="button" class="btn" onClick={() => setPatOpen(false)}>
                  {t('cancel')}
                </button>
                <button
                  type="submit"
                  form="pat-form"
                  class="btn btn-primary"
                  disabled={
                    mutation.busy ||
                    !patName.trim() ||
                    !patProfileId ||
                    (patMode === 'live' && !patConfirmLive)
                  }
                >
                  {t('create')}
                </button>
              </>
            )
          }
        >
          {mintedToken ? (
            <div class="form-stack">
              <div class="callout warn">{t('connectionsTokenOnce')}</div>
              <CopyBar value={mintedToken} label="Bearer Token" />
            </div>
          ) : (
            <form id="pat-form" class="form-stack" onSubmit={onCreatePat}>
              <MutationAlert state={mutation} />
              <div class="field">
                <label>{t('name')}</label>
                <input
                  class="input"
                  required
                  value={patName}
                  onInput={(e) => setPatName((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
              <div class="field">
                <label>Access Profile</label>
                <select
                  class="select"
                  value={patProfileId}
                  onChange={(e) => setPatProfileId((e.currentTarget as HTMLSelectElement).value)}
                >
                  {profiles.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.label} (v{p.version})
                    </option>
                  ))}
                </select>
              </div>
              <div class="form-grid">
                <div class="field">
                  <label>{t('consentMode')}</label>
                  <select
                    class="select"
                    value={patMode}
                    onChange={(e) =>
                      setPatMode((e.currentTarget as HTMLSelectElement).value as 'fixed' | 'live')
                    }
                  >
                    <option value="fixed">fixed</option>
                    <option value="live">live</option>
                  </select>
                </div>
                <div class="field">
                  <label>有效天數 (1–365)</label>
                  <input
                    class="input tabular"
                    type="number"
                    min={1}
                    max={365}
                    value={patDays}
                    onInput={(e) =>
                      setPatDays(Number((e.currentTarget as HTMLInputElement).value) || 90)
                    }
                  />
                </div>
              </div>
              {patMode === 'live' && (
                <label class="check-row">
                  <input
                    type="checkbox"
                    checked={patConfirmLive}
                    onChange={(e) =>
                      setPatConfirmLive((e.currentTarget as HTMLInputElement).checked)
                    }
                  />
                  <span>{t('consentConfirmLive')}</span>
                </label>
              )}
              <label class="check-row">
                <input
                  type="checkbox"
                  checked={patConfirmMcp}
                  onChange={(e) => setPatConfirmMcp((e.currentTarget as HTMLInputElement).checked)}
                />
                <span>{t('consentConfirmExternalMcp')}</span>
              </label>
            </form>
          )}
        </Modal>
      )}

      {memberDrawer && (
        <Drawer
          title={`${t('membersEditPolicy')} — ${String(memberDrawer.username || memberDrawer.user_id)}`}
          onClose={() => setMemberDrawer(null)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setMemberDrawer(null)}>
                {t('cancel')}
              </button>
              <button
                type="button"
                class="btn btn-primary"
                disabled={mutation.busy}
                onClick={() => void onSaveMember()}
              >
                {t('save')}
              </button>
            </>
          }
        >
          <div class="form-stack">
            <MutationAlert state={mutation} />
            <PolicyEditor
              policy={memberPolicy}
              onChange={setMemberPolicy}
              projects={projects}
              sources={sources}
              vpsList={vpsBindings}
              showManage
            />
          </div>
        </Drawer>
      )}

      {inviteOpen && (
        <Modal
          title={t('invitesCreate')}
          onClose={() => {
            setMintedInvite(null);
            setInviteOpen(false);
          }}
          footer={
            mintedInvite ? (
              <button
                type="button"
                class="btn btn-primary"
                onClick={() => {
                  setMintedInvite(null);
                  setInviteOpen(false);
                }}
              >
                {t('close')}
              </button>
            ) : (
              <>
                <button type="button" class="btn" onClick={() => setInviteOpen(false)}>
                  {t('cancel')}
                </button>
                <button
                  type="submit"
                  form="invite-form"
                  class="btn btn-primary"
                  disabled={mutation.busy}
                >
                  {t('create')}
                </button>
              </>
            )
          }
        >
          {mintedInvite ? (
            <div class="form-stack">
              <div class="callout ok">單次邀請代碼已產生（僅顯示一次）：</div>
              <CopyBar value={mintedInvite} label="Invitation Token" />
            </div>
          ) : (
            <form id="invite-form" class="form-stack" onSubmit={onCreateInvite}>
              <MutationAlert state={mutation} />
              <div class="field">
                <label>有效天數 (1–30)</label>
                <input
                  class="input tabular"
                  type="number"
                  min={1}
                  max={30}
                  value={inviteDays}
                  onInput={(e) =>
                    setInviteDays(Number((e.currentTarget as HTMLInputElement).value) || 7)
                  }
                />
              </div>
              <PolicyEditor
                policy={invitePolicy}
                onChange={setInvitePolicy}
                projects={projects}
                sources={sources}
                vpsList={vpsBindings}
                showManage
              />
            </form>
          )}
        </Modal>
      )}

      {connOpen && (
        <Modal
          title="新增全域外部 MCP 連接器"
          onClose={() => setConnOpen(false)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setConnOpen(false)}>
                {t('cancel')}
              </button>
              <button
                type="button"
                class="btn btn-primary"
                disabled={mutation.busy || !connLabel.trim() || !connEndpoint.trim()}
                onClick={async () => {
                  const ok = await mutation.run(() =>
                    spacesApi.createGatewayConnector({
                      label: connLabel.trim(),
                      endpoint: connEndpoint.trim(),
                      protocol: connProto,
                      networks: connNetworks
                        .split(',')
                        .map((s) => s.trim())
                        .filter(Boolean),
                      allow_http: connEndpoint.startsWith('http://'),
                    }),
                  );
                  if (ok) {
                    toast(t('create'), 'ok');
                    setConnOpen(false);
                    setConnLabel('');
                    setConnEndpoint('');
                    await loadAll();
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
              <label>{t('name')}</label>
              <input
                class="input"
                value={connLabel}
                onInput={(e) => setConnLabel((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <div class="field">
              <label>Endpoint URL</label>
              <input
                class="input mono"
                placeholder="https://mcp.example.com/mcp"
                value={connEndpoint}
                onInput={(e) => setConnEndpoint((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <div class="form-grid">
              <div class="field">
                <label>協定</label>
                <select
                  class="select"
                  value={connProto}
                  onChange={(e) => setConnProto((e.currentTarget as HTMLSelectElement).value)}
                >
                  <option value="streamable_http">streamable_http</option>
                  <option value="stateless_http">stateless_http</option>
                </select>
              </div>
              <div class="field">
                <label>允許網路 (逗號分隔)</label>
                <input
                  class="input mono"
                  value={connNetworks}
                  onInput={(e) => setConnNetworks((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
            </div>
          </div>
        </Modal>
      )}

      {acctOpen && (
        <Modal
          title="新增上游服務帳號"
          onClose={() => {
            setAcctToken('');
            setAcctOpen(false);
          }}
          footer={
            <>
              <button
                type="button"
                class="btn"
                onClick={() => {
                  setAcctToken('');
                  setAcctOpen(false);
                }}
              >
                {t('cancel')}
              </button>
              <button
                type="button"
                class="btn btn-primary"
                disabled={mutation.busy || !acctLabel.trim() || !acctConnectorId}
                onClick={async () => {
                  const ok = await mutation.run(() =>
                    spacesApi.createGatewayAccount(spaceId, {
                      connector_id: acctConnectorId,
                      label: acctLabel.trim(),
                      auth_type: acctAuthType,
                      token: acctToken || undefined,
                      sharing: acctSharing,
                    }),
                  );
                  if (ok) {
                    setAcctToken('');
                    setAcctLabel('');
                    setAcctOpen(false);
                    toast(t('create'), 'ok');
                    await loadAll();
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
              <label>連接器</label>
              <select
                class="select"
                value={acctConnectorId}
                onChange={(e) => setAcctConnectorId((e.currentTarget as HTMLSelectElement).value)}
              >
                {gateway.connectors.map((c) => (
                  <option key={String(c.id)} value={String(c.id)}>
                    {String(c.label)}
                  </option>
                ))}
              </select>
            </div>
            <div class="field">
              <label>{t('name')}</label>
              <input
                class="input"
                value={acctLabel}
                onInput={(e) => setAcctLabel((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <div class="form-grid">
              <div class="field">
                <label>驗證方式</label>
                <select
                  class="select"
                  value={acctAuthType}
                  onChange={(e) => setAcctAuthType((e.currentTarget as HTMLSelectElement).value)}
                >
                  <option value="bearer">bearer</option>
                  <option value="api_key">api_key</option>
                  <option value="basic">basic</option>
                  <option value="none">none</option>
                </select>
              </div>
              <div class="field">
                <label>共用範圍</label>
                <select
                  class="select"
                  value={acctSharing}
                  onChange={(e) =>
                    setAcctSharing(
                      (e.currentTarget as HTMLSelectElement).value as 'private' | 'space',
                    )
                  }
                >
                  <option value="space">space</option>
                  <option value="private">private</option>
                </select>
              </div>
            </div>
            {acctAuthType !== 'none' && (
              <div class="field">
                <label>憑證 Token / Secret</label>
                <input
                  class="input mono"
                  type="password"
                  value={acctToken}
                  onInput={(e) => setAcctToken((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
            )}
          </div>
        </Modal>
      )}
    </div>
  );
}
