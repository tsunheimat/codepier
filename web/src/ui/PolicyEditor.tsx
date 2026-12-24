import type {
  AccessPolicy,
  ManageCapability,
  ProjectItem,
  SpaceSource,
  SpaceVpsBinding,
} from '../domains/api';
import { useI18n } from '../i18n';
import type { MessageKey } from '../i18n/zh-Hant';

export const MANAGE_CAPABILITIES = [
  'workspace',
  'members',
  'profiles',
  'resources',
  'connections',
  'audit',
] as const satisfies readonly ManageCapability[];

const MANAGE_CAPABILITY_LABELS: Record<ManageCapability, MessageKey> = {
  workspace: 'manageCapWorkspace',
  members: 'manageCapMembers',
  profiles: 'manageCapProfiles',
  resources: 'manageCapResources',
  connections: 'manageCapConnections',
  audit: 'manageCapAudit',
};

export function PolicyEditor({
  policy,
  onChange,
  projects,
  sources,
  vpsList,
  bindings = [],
  showManage = false,
}: {
  policy: AccessPolicy;
  onChange: (next: AccessPolicy) => void;
  projects: ProjectItem[];
  sources: SpaceSource[];
  vpsList: SpaceVpsBinding[];
  bindings?: Array<{ id: string; alias: string; tools?: string[] }>;
  showManage?: boolean;
}) {
  const { t } = useI18n();

  const projRule = policy.project_rules?.[0];
  const actions = new Set<'read' | 'write' | 'execute'>(projRule?.actions || []);
  const allProjects = Boolean(projRule?.all_projects);
  const selectedProjects = new Set<string>(projRule?.projects || []);

  const vpsRule = policy.vps_rules?.[0];
  const allVps = Boolean(vpsRule?.all_vps);
  const selectedVps = new Set<string>(vpsRule?.vps || []);

  const srcRule = policy.source_rules?.[0];
  const selectedSources = new Set<string>(srcRule?.sources || []);
  const allowProjectCreate = Boolean(srcRule?.actions?.includes('projects.create'));

  const manageSet = new Set<ManageCapability>(policy.manage || []);

  const updateProjectRule = (
    nextActions: Set<'read' | 'write' | 'execute'>,
    nextAll: boolean,
    nextIds: Set<string>,
  ) => {
    const actList = Array.from(nextActions);
    if (actList.length === 0 || (!nextAll && nextIds.size === 0)) {
      onChange({ ...policy, project_rules: [] });
      return;
    }
    if (!nextActions.has('read')) {
      nextActions.add('read');
    }
    onChange({
      ...policy,
      project_rules: [
        {
          actions: Array.from(nextActions),
          all_projects: nextAll,
          projects: nextAll ? [] : Array.from(nextIds),
          excluded_projects: [],
        },
      ],
    });
  };

  const toggleAction = (act: 'read' | 'write' | 'execute') => {
    const next = new Set(actions);
    if (next.has(act)) {
      next.delete(act);
      if (act === 'read') {
        next.clear();
      }
    } else {
      next.add('read');
      next.add(act);
    }
    updateProjectRule(next, allProjects, selectedProjects);
  };

  const toggleProjectId = (id: string) => {
    const next = new Set(selectedProjects);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    const nextActs = actions.size ? actions : new Set<'read' | 'write' | 'execute'>(['read']);
    updateProjectRule(nextActs, false, next);
  };

  const updateVps = (nextAll: boolean, nextIds: Set<string>) => {
    if (!nextAll && nextIds.size === 0) {
      onChange({ ...policy, vps_rules: [] });
      return;
    }
    onChange({
      ...policy,
      vps_rules: [{ all_vps: nextAll, vps: nextAll ? [] : Array.from(nextIds) }],
    });
  };

  const updateSources = (nextIds: Set<string>, nextCreate: boolean) => {
    if (nextIds.size === 0) {
      onChange({ ...policy, source_rules: [] });
      return;
    }
    onChange({
      ...policy,
      source_rules: [
        {
          sources: Array.from(nextIds),
          actions: nextCreate ? ['read', 'projects.create'] : ['read'],
        },
      ],
    });
  };

  const toggleConnector = (bindingId: string, tools: string[]) => {
    const existing = policy.connector_rules || [];
    const found = existing.find((r) => r.binding_id === bindingId);
    if (found) {
      onChange({ ...policy, connector_rules: existing.filter((r) => r.binding_id !== bindingId) });
    } else if (tools.length > 0) {
      onChange({
        ...policy,
        connector_rules: [...existing, { binding_id: bindingId, tools, loading: 'always' }],
      });
    }
  };

  const setConnectorLoading = (bindingId: string, loading: 'always' | 'on_demand') => {
    const existing = policy.connector_rules || [];
    onChange({
      ...policy,
      connector_rules: existing.map((r) => (r.binding_id === bindingId ? { ...r, loading } : r)),
    });
  };

  const toggleManage = (cap: ManageCapability) => {
    const next = new Set<ManageCapability>(manageSet);
    if (next.has(cap)) next.delete(cap);
    else next.add(cap);
    onChange({ ...policy, manage: Array.from(next) });
  };

  return (
    <div class="form-stack">
      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title">專案權限 (Project Rules)</h3>
        </div>
        <div class="panel-body form-stack">
          <div class="flex-row">
            {(['read', 'write', 'execute'] as const).map((act) => (
              <label key={act} class="check-row">
                <input
                  type="checkbox"
                  checked={actions.has(act)}
                  onChange={() => toggleAction(act)}
                />
                <span class="mono">{act}</span>
              </label>
            ))}
          </div>
          <label class="check-row">
            <input
              type="checkbox"
              checked={allProjects}
              onChange={(e) => {
                const checked = (e.currentTarget as HTMLInputElement).checked;
                const nextActs = actions.size
                  ? actions
                  : new Set<'read' | 'write' | 'execute'>(['read']);
                updateProjectRule(nextActs, checked, selectedProjects);
              }}
            />
            <span>全部工作空間專案 (all_projects)</span>
          </label>
          {!allProjects && projects.length > 0 && (
            <div class="flex-row">
              {projects.map((p) => (
                <label key={p.id} class="check-row">
                  <input
                    type="checkbox"
                    checked={selectedProjects.has(p.id)}
                    onChange={() => toggleProjectId(p.id)}
                  />
                  <span>{p.alias}</span>
                </label>
              ))}
            </div>
          )}
        </div>
      </div>

      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title">VPS SSH 權限</h3>
        </div>
        <div class="panel-body form-stack">
          <span class="field-hint">{t('vpsWholeMachineWarning')}</span>
          <label class="check-row">
            <input
              type="checkbox"
              checked={allVps}
              onChange={(e) =>
                updateVps((e.currentTarget as HTMLInputElement).checked, selectedVps)
              }
            />
            <span>全部工作空間 VPS (all_vps)</span>
          </label>
          {!allVps && vpsList.length > 0 && (
            <div class="flex-row">
              {vpsList.map((v) => (
                <label key={v.id} class="check-row">
                  <input
                    type="checkbox"
                    checked={selectedVps.has(v.id)}
                    onChange={() => {
                      const next = new Set(selectedVps);
                      if (next.has(v.id)) next.delete(v.id);
                      else next.add(v.id);
                      updateVps(false, next);
                    }}
                  />
                  <span>{v.name}</span>
                </label>
              ))}
            </div>
          )}
        </div>
      </div>

      {sources.length > 0 && (
        <div class="panel">
          <div class="panel-header">
            <h3 class="panel-title">儲存來源與專案建立</h3>
          </div>
          <div class="panel-body form-stack">
            <div class="flex-row">
              {sources.map((s) => (
                <label key={s.id} class="check-row">
                  <input
                    type="checkbox"
                    checked={selectedSources.has(s.id)}
                    onChange={() => {
                      const next = new Set(selectedSources);
                      if (next.has(s.id)) next.delete(s.id);
                      else next.add(s.id);
                      updateSources(next, allowProjectCreate);
                    }}
                  />
                  <span>{s.name}</span>
                </label>
              ))}
            </div>
            <label class="check-row">
              <input
                type="checkbox"
                checked={allowProjectCreate}
                disabled={selectedSources.size === 0}
                onChange={(e) =>
                  updateSources(selectedSources, (e.currentTarget as HTMLInputElement).checked)
                }
              />
              <span class="mono">projects.create</span>
            </label>
          </div>
        </div>
      )}

      {bindings.length > 0 && (
        <div class="panel">
          <div class="panel-header">
            <h3 class="panel-title">外部 MCP 閘道綁定 (always / on_demand)</h3>
          </div>
          <div class="panel-body form-stack">
            {bindings.map((b) => {
              const rule = (policy.connector_rules || []).find((r) => r.binding_id === b.id);
              const tools = b.tools || [];
              return (
                <div key={b.id} class="space-between">
                  <label class="check-row">
                    <input
                      type="checkbox"
                      checked={Boolean(rule)}
                      onChange={() => toggleConnector(b.id, tools)}
                    />
                    <span class="mono">{b.alias}</span>
                    <span class="muted">({tools.length} tools)</span>
                  </label>
                  {rule && (
                    <select
                      class="select"
                      style={{ width: '140px' }}
                      value={rule.loading || 'always'}
                      onChange={(e) =>
                        setConnectorLoading(
                          b.id,
                          (e.currentTarget as HTMLSelectElement).value as 'always' | 'on_demand',
                        )
                      }
                    >
                      <option value="always">always</option>
                      <option value="on_demand">on_demand</option>
                    </select>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {showManage && (
        <div class="panel">
          <div class="panel-header">
            <h3 class="panel-title">工作空間管理權限 (manage)</h3>
          </div>
          <div class="panel-body flex-row">
            {MANAGE_CAPABILITIES.map((cap) => (
              <label key={cap} class="check-row">
                <input
                  type="checkbox"
                  data-manage-cap={cap}
                  checked={manageSet.has(cap)}
                  onChange={() => toggleManage(cap)}
                />
                <span>{t(MANAGE_CAPABILITY_LABELS[cap])}</span>
              </label>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
