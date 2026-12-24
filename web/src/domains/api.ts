import { api } from '../core/http';

// ---- Shared Domain Types ----

export interface ProjectRule {
  actions: Array<'read' | 'write' | 'execute'>;
  projects: string[];
  all_projects?: boolean;
  excluded_projects?: string[];
}

export interface SourceRule {
  sources: string[];
  actions: Array<'read' | 'projects.create'>;
}

export interface VpsRule {
  vps: string[];
  all_vps?: boolean;
}

export interface ConnectorRule {
  binding_id?: string | null;
  tools?: string[];
  all_connectors?: boolean;
  loading?: 'always' | 'on_demand';
}

export interface DeviceRule {
  actions: ['devices.read'];
  devices: string[];
}

export type ManageCapability =
  'workspace' | 'members' | 'profiles' | 'resources' | 'connections' | 'audit';

export interface AccessPolicy {
  project_rules?: ProjectRule[];
  source_rules?: SourceRule[];
  vps_rules?: VpsRule[];
  connector_rules?: ConnectorRule[];
  device_rules?: DeviceRule[];
  plugin_rules?: unknown[];
  manage?: ManageCapability[];
}

export interface WorkspaceDetail {
  id: string;
  label: string;
  kind: 'personal' | 'workspace';
  active: number | boolean;
  owner_user_id: string;
  version: number;
  created: number;
  manage?: ManageCapability[];
  admin?: boolean;
  capabilities?: string[];
}

export interface DeviceItem {
  id: string;
  name: string;
  enabled: number | boolean;
  online: boolean;
  builtin?: boolean;
  can_manage?: boolean;
  can_configure_roots?: boolean;
  project_count?: number;
  last_seen?: number | null;
  info?: Record<string, unknown>;
  agent?: {
    version?: string;
    target_version?: string;
    update_available?: boolean;
    managed?: boolean;
    service?: boolean;
    status?: string;
    reason?: string;
    actions?: string[];
    can_update?: boolean;
    can_restart?: boolean;
    can_uninstall?: boolean;
  };
}

export interface StoragePool {
  id: string;
  name: string;
  abstract_base: string;
  owner_user_id: string;
  enabled: number | boolean;
  default_fs_device_id: string;
  default_shell_device_id: string | null;
  shell_allowed_device_ids: string[];
  version: number;
  created: number;
  updated: number;
}

export interface StorageMapping {
  id: string;
  pool_id: string;
  device_id: string;
  device_name?: string;
  path: string;
  enabled: number | boolean;
  version: number;
  writable: number | boolean;
  allow_tasks: number | boolean;
  available?: boolean;
  shell_capable?: boolean;
}

export interface SpaceSource {
  id: string;
  space_id: string;
  name: string;
  pool_id: string;
  subpath: string;
  mode: 'read' | 'write';
  allow_tasks: number | boolean;
  files: { mode: 'inherit' | 'custom'; device_id?: string | null };
  shell: {
    mode: 'inherit' | 'custom' | 'disabled';
    default_device_id?: string | null;
    allowed_device_ids?: string[];
  };
  enabled: number | boolean;
  version: number;
  mapping_ids?: string[];
  mappings?: StorageMapping[];
  views?: Array<{
    device_id: string;
    device_name: string;
    root: string;
    logical_root: string;
    shell_capable: boolean;
  }>;
  unavailable?: { code: string; message: string };
}

export interface ProjectItem {
  id: string;
  alias: string;
  description: string;
  mode: 'read' | 'write';
  allow_tasks: boolean;
  root: string;
  online: boolean;
  source_bound: boolean;
  shell_enabled: boolean;
  version: number;
  source_id?: string;
  subpath?: string;
  device_id?: string;
  device_name?: string;
  source_error?: string;
  vps_ids?: string[];
  linked_vps?: Array<{
    id: string;
    name: string;
    host_alias: string;
    online: boolean;
    status: string;
  }>;
}

export interface AccessProfile {
  id: string;
  space_id: string;
  label: string;
  policy: AccessPolicy;
  enabled: number | boolean;
  builtin_tools: 'all' | 'compact';
  tool_descriptions: 'full' | 'short';
  version: number;
  created: number;
  updated: number;
}

export interface ClientConnection {
  id: string;
  label: string;
  profile_id: string;
  profile_label?: string;
  profile_version: number;
  consent_mode: 'fixed' | 'live';
  client_id?: string | null;
  revoked: number | boolean;
  created: number;
}

export interface VpsInventoryItem {
  id: string;
  name: string;
  runner_device_id: string;
  runner_device_name?: string;
  host_alias: string;
  target_fingerprint: string;
  source_status: string;
  source_error: string;
  observed_at: number | null;
  description: string;
  enabled: number | boolean;
  version: number;
  online?: boolean;
}

export interface SpaceVpsBinding {
  id: string;
  space_id: string;
  resource_id: string;
  name: string;
  description: string;
  display_mode: 'top_level' | 'project_only' | 'both';
  enabled: number | boolean;
  version: number;
  host_alias?: string;
  online?: boolean;
  source_status?: string;
  projects?: Array<{ id: string; alias: string }>;
}

export interface OAuthRequestInfo {
  id: string;
  kind: 'workspace' | 'admin';
  instance_admin: boolean;
  scopes: string[];
  selected_space_id: string | null;
  selection_version: number;
  spaces: Array<{ id: string; label: string; kind: string }>;
  client_name: string;
  client_id: string;
  redirect_uri: string;
  resource: string;
  expires: number;
}

// ---- API Helpers ----

export const authApi = {
  providers: () =>
    api.get<{ providers: Array<{ id: string; label: string }> }>('/api/auth/providers'),
  login: (username: string, password: string) =>
    api.post<{ username: string; csrf: string }>('/api/login', { username, password }),
  changePassword: (current_password: string, new_password: string) =>
    api.post('/api/account/password', { current_password, new_password }),
  oauthRequest: (id: string) =>
    api.get<OAuthRequestInfo>(`/api/oauth/requests/${encodeURIComponent(id)}`),
  oauthSelectSpace: (id: string, space_id: string, selection_version: number) =>
    api.post<{ selected_space_id: string; selection_version: number; profiles: AccessProfile[] }>(
      `/api/oauth/requests/${encodeURIComponent(id)}/select-space`,
      { space_id, selection_version },
    ),
  oauthDecide: (id: string, body: Record<string, unknown>) =>
    api.post<{ redirect: string }>(`/api/oauth/requests/${encodeURIComponent(id)}/decide`, body),
};

export const spacesApi = {
  list: () => api.get<{ spaces: WorkspaceDetail[] }>('/api/spaces'),
  get: (id: string) => api.get<WorkspaceDetail>(`/api/spaces/${encodeURIComponent(id)}`),
  create: (label: string, idempotency_key: string) =>
    api.post<WorkspaceDetail>('/api/spaces', { label, idempotency_key }),
  update: (
    id: string,
    body: { label: string; active: boolean; expected_version: number; idempotency_key: string },
  ) => api.put<WorkspaceDetail>(`/api/spaces/${encodeURIComponent(id)}`, body),
  restore: (
    id: string,
    body: { label: string; active: boolean; expected_version: number; idempotency_key: string },
  ) => api.post<WorkspaceDetail>(`/api/spaces/${encodeURIComponent(id)}/restore`, body),
  sources: (spaceId: string) =>
    api.get<{ sources: SpaceSource[] }>(`/api/spaces/${encodeURIComponent(spaceId)}/sources`),
  createSource: (spaceId: string, body: Record<string, unknown>) =>
    api.post<SpaceSource>(`/api/spaces/${encodeURIComponent(spaceId)}/sources`, body),
  updateSource: (spaceId: string, sourceId: string, body: Record<string, unknown>) =>
    api.put<SpaceSource>(
      `/api/spaces/${encodeURIComponent(spaceId)}/sources/${encodeURIComponent(sourceId)}`,
      body,
    ),
  deleteSource: (spaceId: string, sourceId: string, version: number) =>
    api.del(
      `/api/spaces/${encodeURIComponent(spaceId)}/sources/${encodeURIComponent(sourceId)}?expected_version=${version}`,
    ),
  browseSource: (spaceId: string, sourceId: string, path = '.', offset = 0) =>
    api.get<{ entries?: Array<{ path: string; type: string }>; truncated?: boolean }>(
      `/api/spaces/${encodeURIComponent(spaceId)}/sources/${encodeURIComponent(sourceId)}/browse?path=${encodeURIComponent(path)}&offset=${offset}`,
    ),
  projects: (spaceId: string) =>
    api.get<{ projects: ProjectItem[] }>(`/api/spaces/${encodeURIComponent(spaceId)}/projects`),
  createProject: (spaceId: string, body: Record<string, unknown>) =>
    api.post<ProjectItem>(`/api/spaces/${encodeURIComponent(spaceId)}/projects`, body),
  updateProject: (projectId: string, body: Record<string, unknown>) =>
    api.put<ProjectItem>(`/api/projects/${encodeURIComponent(projectId)}`, body),
  deleteProject: (projectId: string, version: number) =>
    api.del(`/api/projects/${encodeURIComponent(projectId)}?expected_version=${version}`),
  projectShell: (projectId: string) =>
    api.get<{
      settings: Record<string, unknown>;
      version: number;
      devices: Array<{ id: string; name: string }>;
      resolved?: Record<string, unknown>;
      resolved_error?: { code: string; message: string };
    }>(`/api/projects/${encodeURIComponent(projectId)}/shell`),
  saveProjectShell: (projectId: string, body: Record<string, unknown>) =>
    api.put(`/api/projects/${encodeURIComponent(projectId)}/shell`, body),
  profiles: (spaceId: string) =>
    api.get<{ profiles: AccessProfile[] }>(`/api/spaces/${encodeURIComponent(spaceId)}/profiles`),
  createProfile: (spaceId: string, body: Record<string, unknown>) =>
    api.post<AccessProfile>(`/api/spaces/${encodeURIComponent(spaceId)}/profiles`, body),
  updateProfile: (spaceId: string, profileId: string, body: Record<string, unknown>) =>
    api.put<AccessProfile>(
      `/api/spaces/${encodeURIComponent(spaceId)}/profiles/${encodeURIComponent(profileId)}`,
      body,
    ),
  connections: (spaceId: string) =>
    api.get<{ connections: ClientConnection[] }>(
      `/api/spaces/${encodeURIComponent(spaceId)}/connections`,
    ),
  createConnection: (spaceId: string, body: Record<string, unknown>) =>
    api.post<{ connection_id: string; token: string }>(
      `/api/spaces/${encodeURIComponent(spaceId)}/connections`,
      body,
    ),
  revokeConnection: (spaceId: string, connectionId: string) =>
    api.post(
      `/api/spaces/${encodeURIComponent(spaceId)}/connections/${encodeURIComponent(connectionId)}/revoke`,
    ),
  members: (spaceId: string) =>
    api.get<{ members: Array<Record<string, unknown>> }>(
      `/api/spaces/${encodeURIComponent(spaceId)}/members`,
    ),
  saveMember: (spaceId: string, userId: string, body: Record<string, unknown>) =>
    api.put(
      `/api/spaces/${encodeURIComponent(spaceId)}/members/${encodeURIComponent(userId)}`,
      body,
    ),
  suspendMember: (spaceId: string, userId: string, blocked: boolean) =>
    api.put(
      `/api/spaces/${encodeURIComponent(spaceId)}/members/${encodeURIComponent(userId)}/suspension`,
      { blocked },
    ),
  invites: (spaceId: string) =>
    api.get<{ invites: Array<Record<string, unknown>> }>(
      `/api/spaces/${encodeURIComponent(spaceId)}/invites`,
    ),
  createInvite: (spaceId: string, body: { policy: AccessPolicy; days: number }) =>
    api.post<{ invitation: string; hash: string }>(
      `/api/spaces/${encodeURIComponent(spaceId)}/invites`,
      body,
    ),
  deleteInvite: (spaceId: string, inviteId: string) =>
    api.del(`/api/spaces/${encodeURIComponent(spaceId)}/invites/${encodeURIComponent(inviteId)}`),
  acceptInvite: (invitation: string) => api.post('/api/iam/invites/accept', { invitation }),
  deviceSelection: (spaceId: string) =>
    api.get<{
      revision: string;
      selected: Array<{ device_id: string; alias: string; name?: string }>;
      available: Array<{ id: string; name: string; online: boolean }>;
    }>(`/api/spaces/${encodeURIComponent(spaceId)}/device-selection`),
  saveDeviceSelection: (spaceId: string, body: Record<string, unknown>) =>
    api.put(`/api/spaces/${encodeURIComponent(spaceId)}/device-selection`, body),
  spaceVps: (spaceId: string) =>
    api.get<{ vps: SpaceVpsBinding[] }>(`/api/spaces/${encodeURIComponent(spaceId)}/vps`),
  vpsSelection: (spaceId: string) =>
    api.get<{
      revision: string;
      items: Array<Record<string, unknown>>;
      available: VpsInventoryItem[];
    }>(`/api/spaces/${encodeURIComponent(spaceId)}/vps-selection`),
  saveVpsSelection: (spaceId: string, body: Record<string, unknown>) =>
    api.put(`/api/spaces/${encodeURIComponent(spaceId)}/vps-selection`, body),
  spaceExecution: (spaceId: string) =>
    api.get<{
      settings: { hooks: unknown[]; tests: unknown[] };
      version: number;
      routes?: Array<Record<string, unknown>>;
    }>(`/api/spaces/${encodeURIComponent(spaceId)}/execution?details=true`),
  saveSpaceExecution: (spaceId: string, body: Record<string, unknown>) =>
    api.put(`/api/spaces/${encodeURIComponent(spaceId)}/execution`, body),
  previewSpaceExecution: (spaceId: string, body: Record<string, unknown>) =>
    api.post<{ routes: Array<Record<string, unknown>> }>(
      `/api/spaces/${encodeURIComponent(spaceId)}/execution/preview`,
      body,
    ),
  projectExecution: (projectId: string) =>
    api.get<{
      settings: { hooks: unknown[]; tests: unknown[] };
      version: number;
      routes?: Array<Record<string, unknown>>;
    }>(`/api/projects/${encodeURIComponent(projectId)}/execution?details=true`),
  saveProjectExecution: (projectId: string, body: Record<string, unknown>) =>
    api.put(`/api/projects/${encodeURIComponent(projectId)}/execution`, body),
  verifyProjectExecution: (projectId: string, idempotency_key: string) =>
    api.post(`/api/projects/${encodeURIComponent(projectId)}/execution/verify`, {
      idempotency_key,
    }),
  gatewayOverview: (spaceId: string) =>
    api.get<{
      connectors: Array<Record<string, unknown>>;
      accounts: Array<Record<string, unknown>>;
      bindings: Array<Record<string, unknown>>;
      grants: Array<Record<string, unknown>>;
      calls: Array<Record<string, unknown>>;
    }>(`/api/spaces/${encodeURIComponent(spaceId)}/mcp-gateway`),
  createGatewayConnector: (body: Record<string, unknown>) =>
    api.post('/api/mcp-gateway/connectors', body),
  createGatewayAccount: (spaceId: string, body: Record<string, unknown>) =>
    api.post(`/api/spaces/${encodeURIComponent(spaceId)}/mcp-gateway/accounts`, body),
  discoverGatewayAccount: (spaceId: string, accountId: string) =>
    api.post(
      `/api/spaces/${encodeURIComponent(spaceId)}/mcp-gateway/accounts/${encodeURIComponent(accountId)}/discover`,
    ),
  createGatewayBinding: (spaceId: string, body: Record<string, unknown>) =>
    api.post(`/api/spaces/${encodeURIComponent(spaceId)}/mcp-gateway/bindings`, body),
  toggleGatewayBinding: (
    spaceId: string,
    bindingId: string,
    enabled: boolean,
    expected_version: number,
  ) =>
    api.patch(
      `/api/spaces/${encodeURIComponent(spaceId)}/mcp-gateway/bindings/${encodeURIComponent(bindingId)}`,
      {
        enabled,
        expected_version,
      },
    ),
  externalPluginsCatalog: () =>
    api.get<{ plugins: Array<Record<string, unknown>> }>('/api/external-plugins'),
  externalIntegrations: (spaceId: string) =>
    api.get<{ integrations: Array<Record<string, unknown>> }>(
      `/api/spaces/${encodeURIComponent(spaceId)}/external-integrations`,
    ),
  toggleExternalIntegration: (
    spaceId: string,
    id: string,
    enabled: boolean,
    expected_version: number,
  ) =>
    api.patch(
      `/api/spaces/${encodeURIComponent(spaceId)}/external-integrations/${encodeURIComponent(id)}`,
      {
        enabled,
        expected_version,
      },
    ),
};

export const devicesApi = {
  list: () => api.get<{ devices: DeviceItem[] }>('/api/devices'),
  create: (name: string, hub_url: string) =>
    api.post<{ id: string; name: string; secret: string; pairing: Record<string, unknown> }>(
      '/api/devices',
      { name, hub_url },
    ),
  update: (id: string, body: { name?: string; enabled?: boolean }) =>
    api.patch(`/api/devices/${encodeURIComponent(id)}`, body),
  rotate: (id: string) =>
    api.post<{ id: string; secret: string; pairing: Record<string, unknown> }>(
      `/api/devices/${encodeURIComponent(id)}/rotate`,
    ),
  remove: (id: string) => api.del(`/api/devices/${encodeURIComponent(id)}`),
  roots: (id: string) =>
    api.get<{ roots: Array<{ path: string; writable: boolean }>; revision: number }>(
      `/api/devices/${encodeURIComponent(id)}/roots`,
    ),
  saveRoots: (id: string, roots: Array<{ path: string; writable: boolean }>, revision: number) =>
    api.put(`/api/devices/${encodeURIComponent(id)}/roots`, { roots, revision }),
  installTicket: (
    id: string,
    body: {
      hub_url: string;
      platform: 'posix' | 'windows';
      allow_root: string;
      enable_execution: boolean;
    },
  ) =>
    api.post<{ command: string; expires_at?: number }>(
      `/api/devices/${encodeURIComponent(id)}/install-ticket`,
      body,
    ),
  agentUpdate: (id: string, idempotency_key: string) =>
    api.post(`/api/devices/${encodeURIComponent(id)}/agent-update`, { idempotency_key }),
  agentRestart: (id: string, idempotency_key: string) =>
    api.post(`/api/devices/${encodeURIComponent(id)}/agent-restart`, { idempotency_key }),
  agentUninstall: (id: string, idempotency_key: string, confirmation: string) =>
    api.post(`/api/devices/${encodeURIComponent(id)}/agent-uninstall`, {
      idempotency_key,
      confirmation,
    }),
  settings: (id: string) =>
    api.get<Record<string, unknown>>(`/api/devices/${encodeURIComponent(id)}/settings`),
  saveSettings: (id: string, body: Record<string, unknown>) =>
    api.post<Record<string, unknown>>(`/api/devices/${encodeURIComponent(id)}/settings`, body),
  sshHosts: (id: string) =>
    api.get<{ hosts?: Array<Record<string, unknown>>; discovery?: Record<string, unknown> }>(
      `/api/devices/${encodeURIComponent(id)}/ssh-hosts`,
    ),
};

export const poolsApi = {
  list: () => api.get<{ pools: StoragePool[] }>('/api/storage-pools'),
  create: (body: Record<string, unknown>) => api.post<StoragePool>('/api/storage-pools', body),
  update: (id: string, body: Record<string, unknown>) =>
    api.put<StoragePool>(`/api/storage-pools/${encodeURIComponent(id)}`, body),
  remove: (id: string, version: number) =>
    api.del(`/api/storage-pools/${encodeURIComponent(id)}?expected_version=${version}`),
  mappings: (poolId: string) =>
    api.get<{ mappings: StorageMapping[] }>(
      `/api/storage-pools/${encodeURIComponent(poolId)}/mappings`,
    ),
  createMapping: (poolId: string, body: Record<string, unknown>) =>
    api.post<StorageMapping>(`/api/storage-pools/${encodeURIComponent(poolId)}/mappings`, body),
  updateMapping: (poolId: string, mappingId: string, body: Record<string, unknown>) =>
    api.put<StorageMapping>(
      `/api/storage-pools/${encodeURIComponent(poolId)}/mappings/${encodeURIComponent(mappingId)}`,
      body,
    ),
  deleteMapping: (poolId: string, mappingId: string, version: number) =>
    api.del(
      `/api/storage-pools/${encodeURIComponent(poolId)}/mappings/${encodeURIComponent(mappingId)}?expected_version=${version}`,
    ),
};

export const vpsApi = {
  list: () => api.get<{ vps: VpsInventoryItem[] }>('/api/vps'),
  update: (id: string, body: Record<string, unknown>) =>
    api.put<VpsInventoryItem>(`/api/vps/${encodeURIComponent(id)}`, body),
  remove: (id: string, version: number) =>
    api.del(`/api/vps/${encodeURIComponent(id)}?expected_version=${version}`),
};

export const activityApi = {
  callLog: (params = '') =>
    api.get<{ items: Array<Record<string, unknown>>; next_cursor?: string | null }>(
      `/api/call-log${params ? '?' + params : ''}`,
    ),
  callLogDetail: (id: string) =>
    api.get<Record<string, unknown>>(`/api/call-log/${encodeURIComponent(id)}`),
  conversations: (params = '') =>
    api.get<{ conversations: Array<Record<string, unknown>> }>(
      `/api/conversations${params ? '?' + params : ''}`,
    ),
  auditSessions: (params = '') =>
    api.get<{ sessions: Array<Record<string, unknown>> }>(
      `/api/audit/sessions${params ? '?' + params : ''}`,
    ),
  audit: (params = '') =>
    api.get<{ events: Array<Record<string, unknown>> }>(`/api/audit${params ? '?' + params : ''}`),
  operations: (params = '') =>
    api.get<{ operations: Array<Record<string, unknown>> }>(
      `/api/operations${params ? '?' + params : ''}`,
    ),
  operation: (id: string) =>
    api.get<Record<string, unknown>>(`/api/operations/${encodeURIComponent(id)}`),
  releaseSourceHold: (id: string) =>
    api.post(`/api/operations/${encodeURIComponent(id)}/release-source`, {
      confirmed_remote_stopped: true,
      expected_state: 'needs_review',
    }),
};

export const settingsApi = {
  me: () => api.get<Record<string, unknown>>('/api/iam/me'),
  sessions: () => api.get<{ sessions: Array<Record<string, unknown>> }>('/api/iam/sessions'),
  revokeSession: (id: string) => api.del(`/api/iam/sessions/${encodeURIComponent(id)}`),
  unlinkIdentity: (id: string) => api.del(`/api/iam/identities/${encodeURIComponent(id)}`),
  users: () => api.get<{ users: Array<Record<string, unknown>> }>('/api/iam/users'),
  updateUser: (
    id: string,
    body: { active: boolean; instance_admin: boolean; expected_version: number },
  ) => api.put(`/api/iam/users/${encodeURIComponent(id)}`, body),
  oidcProviders: () =>
    api.get<{ providers: Array<Record<string, unknown>> }>('/api/iam/oidc/providers'),
  createOidcProvider: (body: Record<string, unknown>) => api.post('/api/iam/oidc/providers', body),
  updateOidcProvider: (id: string, body: Record<string, unknown>) =>
    api.put(`/api/iam/oidc/providers/${encodeURIComponent(id)}`, body),
  checkOidcProvider: (id: string) =>
    api.post<Record<string, unknown>>(`/api/iam/oidc/providers/${encodeURIComponent(id)}/check`),
  oidcMappings: (id: string) =>
    api.get<{ mappings: Array<Record<string, unknown>> }>(
      `/api/iam/oidc/providers/${encodeURIComponent(id)}/mappings`,
    ),
  createOidcMapping: (id: string, body: Record<string, unknown>) =>
    api.post(`/api/iam/oidc/providers/${encodeURIComponent(id)}/mappings`, body),
  deleteOidcMapping: (id: string) => api.del(`/api/iam/oidc/mappings/${encodeURIComponent(id)}`),
  reconcileOidc: () => api.post('/api/iam/oidc/reconcile'),
  instanceSettings: () =>
    api.get<{ public_url: string; mcp_url: string; admin_mcp_url?: string; version: string }>(
      '/api/settings',
    ),
  saveInstanceSettings: (public_url: string) => api.put('/api/settings', { public_url }),
  adminTokens: () => api.get<{ tokens: Array<Record<string, unknown>> }>('/api/admin-mcp/tokens'),
  createAdminToken: (label: string, days: number) =>
    api.post<{ token: string; id: string }>('/api/admin-mcp/tokens', { label, days }),
  revokeAdminToken: (id: string) =>
    api.post(`/api/admin-mcp/tokens/${encodeURIComponent(id)}/revoke`),
  overview: () => api.get<Record<string, unknown>>('/api/overview'),
  panelUpdateStatus: () => api.get<Record<string, unknown>>('/api/panel-update/status'),
  panelUpdateCheck: (idempotency_key: string) =>
    api.post<Record<string, unknown>>('/api/panel-update/check', { idempotency_key }),
  panelUpdateApply: (body: Record<string, unknown>) =>
    api.post<Record<string, unknown>>('/api/panel-update/apply', body),
};
