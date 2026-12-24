"""Direct workspace-member and profile policies; there is no Role indirection.

Actions are intersected for each concrete workspace resource, never as a Cartesian
product of independent action and resource lists. A connection owns its identity.
"""
from __future__ import annotations

import json
from functools import reduce
from typing import Literal

from pydantic import Field, model_validator

from hub.external_plugins.rules import PluginRule, intersect as intersect_plugins
from shared.workspace_contracts import (WorkspaceModel, ProjectRule, DeviceRule, SourceRule,
                                        ConnectorRule, VPSRule, CAPABILITIES)
from shared.util import DevError


class AccessPolicy(WorkspaceModel):
    manage: list[Literal['workspace', 'members', 'profiles', 'resources', 'connections', 'audit']] = Field(default_factory=list, max_length=6)
    project_rules: list[ProjectRule] = Field(default_factory=list, max_length=1000)
    device_rules: list[DeviceRule] = Field(default_factory=list, max_length=500)
    source_rules: list[SourceRule] = Field(default_factory=list, max_length=500)
    connector_rules: list[ConnectorRule] = Field(default_factory=list, max_length=500)
    vps_rules: list[VPSRule] = Field(default_factory=list, max_length=500)
    plugin_rules: list[PluginRule] = Field(default_factory=list, max_length=256)

    @model_validator(mode='after')
    def distinct(self):
        if len(self.manage) != len(set(self.manage)):
            raise ValueError('Management capabilities must be distinct')
        if sum(len(r.actions) * max(1, len(r.projects)) for r in self.plugin_rules) > 256:
            raise ValueError('At most 256 explicit plugin action/resource pairs are supported')
        return self


def _policy(row):
    try:
        return AccessPolicy.model_validate(json.loads(row['policy']))
    except (ValueError, TypeError, KeyError) as exc:
        raise DevError('INVALID_POLICY', 'Workspace policy is invalid; no authority was inferred', 403) from exc


def project_actions(policy, project_id):
    return {action for rule in policy.project_rules
            if project_id not in rule.excluded_projects and (rule.all_projects or project_id in rule.projects)
            for action in rule.actions}


def vps_actions(policy, identifier):
    # VPS allocation is indivisible Shell access, not a read/execute matrix.
    return {'read', 'execute'} if any(rule.all_vps or identifier in rule.vps for rule in policy.vps_rules) else set()


def device_actions(policy, identifier):
    return {a for rule in policy.device_rules if identifier in rule.devices for a in rule.actions}


def source_actions(policy, identifier):
    return {a for rule in policy.source_rules if identifier in rule.sources for a in rule.actions}


def connector_tools(policy, identifier, approved_tools=None):
    explicit = {t for rule in policy.connector_rules if rule.binding_id == identifier for t in rule.tools}
    if any(rule.all_connectors for rule in policy.connector_rules):
        return set(approved_tools or ()) | explicit
    return explicit


def connector_loading(policy, identifier):
    explicit = [rule.loading for rule in policy.connector_rules if rule.binding_id == identifier]
    if explicit:
        return 'always' if 'always' in explicit else 'on_demand'
    wildcard = [rule.loading for rule in policy.connector_rules if rule.all_connectors]
    if wildcard:
        return 'always' if 'always' in wildcard else 'on_demand'
    return 'always'


def member_policy(store, user_id, space_id):
    from hub import iam
    cache = iam.memo(store)
    key = ('member_policy', user_id, space_id)
    if cache is not None and key in cache:
        return cache[key]
    member = iam.membership(store, user_id, space_id)
    result = AccessPolicy.model_validate(member['policy'])
    if cache is not None:
        cache[key] = result
    return result


def owner_policy():
    """The creator receives explicit direct rights; an account title grants none."""
    return AccessPolicy.model_validate({
        'manage': ['workspace', 'members', 'profiles', 'resources', 'connections', 'audit'],
        'project_rules': [{'all_projects': True, 'actions': sorted(CAPABILITIES)}],
        'vps_rules': [{'all_vps': True}],
    })


def scoped_ids(store, space_id):
    return {
        'project': [r['id'] for r in store.all('SELECT id FROM projects WHERE space_id=?', (space_id,))],
        'device': [r['device_id'] for r in store.all('SELECT device_id FROM space_devices WHERE space_id=? AND enabled=1', (space_id,))],
        'source': [r['id'] for r in store.all('SELECT id FROM space_sources WHERE space_id=? AND enabled=1', (space_id,))],
        'vps': [r['id'] for r in store.all('SELECT id FROM space_vps WHERE space_id=?', (space_id,))],
        'connector': [r['id'] for r in store.all('SELECT id FROM gateway_bindings WHERE space_id=?', (space_id,))],
    }


def intersect_policies(store, space_id, *policies):
    """Return a concrete, workspace-bounded policy for this authorization decision."""
    if not policies:
        return AccessPolicy()
    ids = scoped_ids(store, space_id)
    def actions(kind, getter):
        return [(identifier, reduce(set.intersection, (getter(p, identifier) for p in policies)))
                for identifier in ids[kind]]
    projects = [ProjectRule.model_construct(projects=[i], excluded_projects=[], all_projects=False, actions=sorted(a))
                for i, a in actions('project', project_actions) if 'read' in a]
    devices = [DeviceRule.model_construct(devices=[i], actions=sorted(a))
               for i, a in actions('device', device_actions) if a]
    folders = [SourceRule.model_construct(sources=[i], actions=sorted(a))
               for i, a in actions('source', source_actions) if 'read' in a]
    # Preserve an explicitly consented future-VPS selector through intersection.
    # Every policy must grant it; a narrow member/connection still narrows it.
    vps = ([VPSRule.model_construct(vps=[], all_vps=True)] if all(any(r.all_vps for r in p.vps_rules) for p in policies)
           else [VPSRule.model_construct(vps=[i], all_vps=False) for i, a in actions('vps', vps_actions) if a])
    binding_tools = {}
    if any(any(r.all_connectors for r in p.connector_rules) for p in policies):
        for row in store.all('SELECT id, tools FROM gateway_bindings WHERE space_id=?', (space_id,)):
            binding_tools[row['id']] = {t['name'] for t in json.loads(row['tools'])}
    connectors = []
    for i in ids['connector']:
        approved = binding_tools.get(i)
        shared = reduce(set.intersection, (connector_tools(p, i, approved) for p in policies))
        if shared:
            loading = 'on_demand' if any(connector_loading(p, i) == 'on_demand' for p in policies) else 'always'
            connectors.append(ConnectorRule.model_construct(binding_id=i, tools=sorted(shared), all_connectors=False, loading=loading))
    plugins = policies[0].plugin_rules
    for policy in policies[1:]:
        if plugins:
            plugins = intersect_plugins(
                AccessPolicy.model_construct(
                    manage=[], project_rules=[], device_rules=[], source_rules=[],
                    vps_rules=[], connector_rules=[], plugin_rules=plugins,
                ),
                policy,
            )
    return AccessPolicy.model_construct(manage=[], project_rules=projects, device_rules=devices,
        source_rules=folders, vps_rules=vps, connector_rules=connectors, plugin_rules=plugins)


def connection_binding(store, grant):
    from hub import iam
    if not grant or grant.get('revoked') or not grant.get('profile_id') or not grant.get('space_id'):
        raise DevError('INVALID_TOKEN', 'Connection is revoked or has no workspace/profile identity', 401)
    iam.validate_grant(store, grant)
    profile = store.one('SELECT * FROM access_profiles WHERE id=? AND space_id=?',
                        (grant['profile_id'], grant['space_id']))
    if not profile:
        raise DevError('INVALID_TOKEN', 'The immutable connection profile no longer exists', 401)
    if grant['consent_mode'] not in {'fixed', 'live'}:
        raise DevError('INVALID_TOKEN', 'Invalid connection consent mode', 401)
    return profile


def connection_policy(store, grant):
    from hub import iam
    cache = iam.memo(store)
    key = ('connection_policy', grant.get('id'), grant.get('profile_id'), grant.get('space_id'),
           grant.get('user_id'), grant.get('consent_mode'), grant.get('revoked'),
           grant.get('resource_policy'), grant.get('user_epoch'), grant.get('identity_id')) if isinstance(grant, dict) else None
    if cache is not None and key is not None and key in cache:
        return cache[key]
    profile = connection_binding(store, grant)
    if not profile['enabled']:
        result = AccessPolicy()
    else:
        policies = [member_policy(store, grant['user_id'], grant['space_id']), _policy(profile)]
        if grant['consent_mode'] == 'fixed':
            snapshot = _policy({'policy': grant['resource_policy']})
            if any(r.all_projects for r in snapshot.project_rules) or any(r.all_connectors for r in snapshot.connector_rules):
                raise DevError('INVALID_TOKEN', 'A fixed connection cannot contain future-project or wildcard connector selectors', 401)
            policies.append(snapshot)
        result = intersect_policies(store, grant['space_id'], *policies)
    if cache is not None and key is not None:
        cache[key] = result
    return result


def principal_grant(store, principal):
    if not principal.grant_id:
        return None
    grant = store.one('SELECT * FROM grants WHERE id=?', (principal.grant_id,))
    if not grant or any(grant[k] != getattr(principal, k) for k in ('user_id', 'space_id', 'profile_id')):
        raise DevError('INVALID_TOKEN', 'Connection identity does not match its authenticated binding', 401)
    return grant


def principal_policy(store, principal):
    grant = principal_grant(store, principal)
    return connection_policy(store, grant) if grant else member_policy(store, principal.user_id, principal.space_id)


def project_scopes(store, principal, project_id):
    from hub import iam
    iam.project_in_space(store, principal, project_id)
    return project_actions(principal_policy(store, principal), project_id)


def require_access(store, principal, action, *, project_id=None, device_id=None, source_id=None, creation=None):
    from hub import iam
    principal = iam.live_principal(store, principal)
    policy = principal_policy(store, principal)
    if action in {'get_profile', 'get_access_context'}:
        return policy
    if project_id is not None:
        iam.project_in_space(store, principal, project_id)
        allowed = project_actions(policy, project_id)
    elif source_id is not None:
        row = store.one('SELECT id FROM space_sources WHERE id=? AND space_id=? AND enabled=1', (source_id, principal.space_id))
        allowed = source_actions(policy, source_id) if row else set()
        if not principal.grant_id and ('workspace' in policy.manage or 'resources' in policy.manage) and row:
            allowed |= {'read', 'projects.create'}
    elif device_id is not None:
        row = store.one('SELECT device_id FROM space_devices WHERE device_id=? AND space_id=? AND enabled=1', (device_id, principal.space_id))
        allowed = device_actions(policy, device_id) if row else set()
        if not principal.grant_id and ('workspace' in policy.manage or 'resources' in policy.manage) and row:
            allowed |= {'devices.read'}
    elif action == 'read':
        return policy  # Discovery only; each returned resource is checked separately.
    else:
        allowed = set()
    if action not in allowed:
        raise DevError('WORKSPACE_POLICY_DENIED', 'This connection/member cannot perform that action on this workspace resource', 403)
    return policy


def validate_policy(store, space_id, policy):
    """Prevent configuration from naming inventory resources outside the workspace."""
    available = {k: set(v) for k, v in scoped_ids(store, space_id).items()}
    selections = {
        'project': {i for r in policy.project_rules for i in r.projects + r.excluded_projects},
        'device': {i for r in policy.device_rules for i in r.devices},
        'source': {i for r in policy.source_rules for i in r.sources},
        'vps': {i for r in policy.vps_rules for i in r.vps},
        'connector': {r.binding_id for r in policy.connector_rules if not r.all_connectors and r.binding_id},
    }
    for kind, ids in selections.items():
        if not ids <= available[kind]:
            raise DevError('RESOURCE_OUTSIDE_WORKSPACE', 'The policy selects a '+kind+' resource not provided by this workspace', 403)
    for rule in policy.connector_rules:
        if rule.all_connectors:
            continue
        binding = store.one('SELECT tools FROM gateway_bindings WHERE id=? AND space_id=?', (rule.binding_id, space_id))
        if not set(rule.tools) <= {t['name'] for t in json.loads(binding['tools'])}:
            raise DevError('MCP_TOOL_NOT_APPROVED', 'Select only reviewed tools in this workspace binding', 403)
    from hub.external_plugins.rules import validate_rules
    validate_rules(store, policy.plugin_rules, space_id)
    return policy


def policy_capabilities(policy):
    scopes = {'read'}
    for rule in policy.project_rules:
        scopes.update(rule.actions)
    for rule in policy.device_rules:
        scopes.update(rule.actions)
    for rule in policy.source_rules:
        scopes.update(rule.actions)
    if policy.vps_rules:
        scopes.add('execute')
    return scopes
