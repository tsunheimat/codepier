"""One workspace-source resolver for all projects and durable execution plans.

No route objects grant authority. A project references one workspace folder;
execution, recovery and node-local worktrees retain their selected source identity.
"""
from __future__ import annotations

import json
from pathlib import PurePosixPath, PureWindowsPath

from hub import iam
from hub.permissions import project_scopes, require_access
from hub.workspace_sources import (source_views, select_view, resolve_shell, require_target_consent,
    target_fingerprint, fingerprint, execution_options)
from shared.execution_hooks import plan_hooks
from shared.mcp_presentation import TOOL_NAMES, compact_bootstrap_execution
from shared.routing_contracts import SpaceExecutionSettings, RoutedExecution
from shared.session_contracts import SESSION_CONTROL_OPERATIONS
from shared.util import DevError

GIT_TOOLS=frozenset({'git_status','git_diff','git_log'})
SOURCE_BUSY = 'Waiting for another operation on this shared source'
SOURCE_REVIEW = 'Waiting for recovery or confirmed release of a shared source held by an operation in needs_review'
LEGACY_REVIEW_PREFIX = 'Waiting for manual source-lock release on needs_review operation '


def source_wait_details(message):
    # A blocker may belong to another connection or workspace. Even receipts
    # created by an older Hub must not identify that private operation.
    if message == SOURCE_REVIEW or (message or '').startswith(LEGACY_REVIEW_PREFIX):
        return {'wait_reason': 'source_needs_review', 'transport_error': SOURCE_REVIEW}
    if message == SOURCE_BUSY:
        return {'wait_reason': 'source_busy', 'transport_error': SOURCE_BUSY}
    return {}


def family_for(tool,args):
    if tool=='routed_job_control':
        return 'test'
    if tool in {'exec','routed_exec','session','vps_artifact_stage'}:
        return 'ssh' if args.get('target','agent')!='agent' else args.get('action','shell')
    if tool in GIT_TOOLS:
        return 'git'
    if tool in {'shell_exec','tasks_run','tasks_list','execution_info'}:
        return 'shell'
    return 'files'


def settings(store,project):
    space=store.one('SELECT * FROM space_execution_settings WHERE space_id=?',(project['space_id'],))
    local=store.one('SELECT * FROM project_execution_settings WHERE project_id=?',(project['id'],))
    try:
        return (SpaceExecutionSettings.model_validate(json.loads(space['settings']) if space else {}),
                SpaceExecutionSettings.model_validate(json.loads(local['settings']) if local else {}),space,local)
    except (ValueError,TypeError) as exc:
        raise DevError('EXECUTION_SETTINGS_INVALID','Stored execution settings cannot be applied safely',409) from exc


class ProjectRouting:
    def __init__(self,runtime):
        self.runtime,self.store=runtime,runtime.store

    def select(self,project,tool,args,principal,*,family=None,pinned_device=None):
        principal=iam.live_principal(self.store,principal)
        if project['space_id']!=principal.space_id:
            raise DevError('PROJECT_NOT_FOUND','Project is not provided by this connection',404)
        family=family or family_for(tool,args)
        require_access(self.store,principal,'read',project_id=project['id'])
        requested=args.get('execution_device_id') or None
        selected=pinned_device or requested
        if family=='files' and selected:
            if requested and not pinned_device:
                raise DevError('INVALID_DEVICE_SELECTION','File tools use the workspace files mapping')
            source=source_views(self.store,project)
            view=source['views'].get(selected)
            if not view:
                raise DevError('SOURCE_DEVICE_UNAVAILABLE','The original source view is no longer available',409)
        else:
            view=select_view(self.store,project,family,selected)
        require_target_consent(self.store,principal,project,view)
        if tool == 'routed_job_control':
            # A policy edit governs new submissions. A control must still pass
            # live authorization and match the original source, device and owner.
            original = self.runtime.operation_row(args['original_operation_id'], principal)
            plan = json.loads(original.get('authorization_context') or '{}').get('_execution_plan', {})
            if plan.get('provider') != 'rch' or original['tool'] != 'routed_exec':
                raise DevError('RCH_ORIGINAL_SCOPE', 'Select the original RCH test operation', 403)
        else:
            space,local,_,_=settings(self.store,project)
            plan=plan_hooks(family,{'provider':'device'},space.hooks,local.hooks)
        if plan['provider']=='rch' and tool not in {'exec','routed_exec','routed_job_control','project_tests_list','get_execution_options'}:
            raise DevError('RCH_EXPLICIT_TEST_REQUIRED','Use exec action=test with direct argv or a configured test task',409)
        context={'family':family,'device_id':view['device_id'],'source_key':view['source_key'],
                 'subpath':view['source_path'],'view_hash':target_fingerprint(view),'plan_hash':fingerprint(plan)}
        selected={**project,'device_id':view['device_id'],'device_name':view['device_name'],'device_enabled':1,
                'root':view['root'],'logical_root':view['logical_root'],'mode':view['mode'],'allow_tasks':view['allow_tasks'],
                '_route_context':context,'_execution_plan':plan,
                '_source_boundary':{'mount':view['mount'],'subpath':view['subpath'],'protocol':1}}
        if tool in {'open_workspace','project_context'}:
            bootstrap=self.bootstrap_execution(project,view,principal)
            if bootstrap is not None:
                selected['_bootstrap_execution']=bootstrap
        return selected

    def bootstrap_execution(self,project,files_view,principal):
        scopes=sorted(project_scopes(self.store,principal,project['id']))
        caller_permitted='execute' in scopes
        folder=self.store.one('SELECT mode,allow_tasks FROM space_sources WHERE id=? AND space_id=?',
                              (project['source_id'],principal.space_id))
        source_allows_tasks=bool(folder and folder['allow_tasks'] and folder['mode']=='write')
        try:
            shell_view=select_view(self.store,project,'shell')
            require_target_consent(self.store,principal,project,shell_view)
        except DevError as exc:
            return {
                'allow_tasks':False if exc.code in {'TASKS_DISABLED','READ_ONLY'} else source_allows_tasks,
                'tasks':{'enabled':False,'items':[]},
                'execution':compact_bootstrap_execution({
                    'shell':{
                        'enabled':False,
                        'configured_enabled':False,
                        'caller_permitted':caller_permitted,
                        'effective_ready':False,
                        'denial':{'code':exc.code,'message':exc.message},
                    }
                }),
            }
        if shell_view['device_id']==files_view['device_id']:
            return None
        device_row=self.store.one('SELECT enabled,info FROM devices WHERE id=?',(shell_view['device_id'],))
        info=json.loads(device_row['info'] or '{}') if device_row and device_row.get('info') else {}
        caps=info.get('shell_capabilities') if isinstance(info.get('shell_capabilities'),dict) else {}
        online=bool(device_row and device_row['enabled'] and self.runtime.online(shell_view['device_id']))
        allow_tasks=bool(shell_view['allow_tasks'] and source_allows_tasks)
        configured_enabled=bool(caps.get('enabled',info.get('shell_enabled') is not False))
        allowed_projects=caps.get('projects')
        project_allowed=(True if not isinstance(allowed_projects,list)
                         else ('*' in allowed_projects or project['alias'] in allowed_projects or project['id'] in allowed_projects))
        if shell_view['mode']!='write':
            denial=('READ_ONLY','项目或本机授权目录是只读的')
        elif not allow_tasks:
            denial=('TASKS_DISABLED','面板项目与本机目录必须同时允许执行任务')
        elif not configured_enabled:
            denial=('SHELL_DISABLED','请在本机 Agent 配置中开启 shell.enabled 完整执行权限')
        elif not project_allowed:
            denial=('SHELL_NOT_ALLOWED','该项目未在本机 shell.projects 中授权')
        elif not caller_permitted:
            denial=('INSUFFICIENT_SCOPE','当前连接 Profile 未授予 execute 执行权限')
        elif not online:
            denial=('DEVICE_OFFLINE','执行节点当前离线')
        else:
            denial=None
        effective_ready=denial is None
        tasks_enabled=bool(allow_tasks and caller_permitted and online)
        tasks_items=[]
        if tasks_enabled and isinstance(caps.get('tasks'),list):
            for item in caps['tasks']:
                if not isinstance(item,dict):
                    continue
                allowed=item.get('projects',[])
                if isinstance(allowed,list) and ('*' in allowed or project['alias'] in allowed or project['id'] in allowed):
                    tasks_items.append({'name':item.get('name',''),'description':item.get('description','')})
                    if len(tasks_items)==32:
                        break
        raw_tools=caps.get('tools')
        tools_map={name:bool(raw_tools[name]) for name in TOOL_NAMES if name in raw_tools} if isinstance(raw_tools,dict) else None
        exec_payload=compact_bootstrap_execution({
            'shell':{
                'enabled':effective_ready,
                'configured_enabled':configured_enabled,
                'caller_permitted':caller_permitted,
                'effective_ready':effective_ready,
                'denial':{'code':denial[0],'message':denial[1]} if denial else None,
                'executable':caps.get('executable') or 'sh',
                'executable_available':bool(caps.get('executable_available',True)),
                'max_timeout_seconds':int(caps.get('max_timeout_seconds') or 86400),
                'next':'shell_exec' if effective_ready else None,
            },
            **({'tools':tools_map} if tools_map else {}),
            'ssh':{
                'enabled':bool(info.get('ssh_enabled')),
                'target':'vps:<saved-binding-id>',
            },
        })
        tasks_block={'enabled':tasks_enabled,'items':tasks_items}
        if tasks_enabled:
            tasks_block['next']='tasks_list'
        return {'allow_tasks':allow_tasks,'tasks':tasks_block,'execution':exec_payload}

    def prepare_execution(self,name,args,project):
        if name!='exec' or args.get('target','agent')!='agent':
            return name,args
        values=dict(args)
        if values.get('action')=='test' and values.get('task'):
            space,local,_,_=settings(self.store,project)
            recipes={r.name:r for r in space.tests}
            recipes.update({r.name:r for r in local.tests})
            recipe=recipes.get(values['task'])
            if not recipe:
                raise DevError('TEST_COMMAND_NOT_FOUND','This project has no configured test with that name',404)
            if values.get('env') or values.get('cwd','.')!='.':
                raise DevError('TEST_COMMAND_OVERRIDE','A configured test uses its reviewed cwd and environment',400)
            values.update(argv=recipe.argv,command='',task='',cwd=recipe.cwd,
                          timeout_seconds=min(values.get('timeout_seconds',3600),recipe.timeout_seconds))
        if project.get('_execution_plan', {}).get('provider') == 'rch' and values.get('env'):
            raise DevError('RCH_ENV_DENIED', 'RCH tests do not accept client environment overrides', 403)
        values.pop('execution_device_id',None)  # Trusted selection is already pinned in the project envelope.
        return 'routed_exec',RoutedExecution.model_validate(values).model_dump()

    def hydrate(self,project,principal):
        require_access(self.store,principal,'read',project_id=project['id'])
        try:
            view=select_view(self.store,project)
            require_target_consent(self.store,principal,project,view)
            folder=self.store.one('SELECT mode,allow_tasks FROM space_sources WHERE id=? AND space_id=?',
                                  (project['source_id'],principal.space_id))
            return {**project,'device_id':view['device_id'],'device_name':view['device_name'],'root':view['root'],
                    'logical_root':view['logical_root'],'device_enabled':1,'mode':view['mode'],
                    'allow_tasks':bool(folder['allow_tasks']),'source_bound':True}
        except DevError as exc:
            return {**project,'device_id':'','device_name':'','root':'','logical_root':'','device_enabled':0,
                    'mode':'read','allow_tasks':False,'source_bound':False,'source_error':exc.code}

    def before_admission(self,project,name,args,caller):
        if name=='session' and project.get('_session_context') and not project['_session_context'].get('opening'):
            self.runtime.execution_sessions.validate(caller,project)
            return project,name,args
        if args.get('target','agent')!='agent':
            vps_args = {**args, 'project': ''} if name == 'vps_artifact_stage' else args
            selected=self.runtime.vps.execution_project(vps_args,caller)
            if project.get('_session_context'):
                selected['_session_context']=project['_session_context']
            if name == 'vps_artifact_stage' and project.get('root'):
                selected['root'] = project['root']
                selected['mode'] = project.get('mode', 'read')
                selected['allow_tasks'] = project.get('allow_tasks', False)
            return selected,name,args
        if not project.get('id'):
            return project,name,args
        current=iam.project_in_space(self.store,caller,project['id'])
        pinned=project.get('_route_context',{}).get('device_id')
        if name=='routed_job_control':
            original=self.runtime.operation_row(args['original_operation_id'],caller)
            pinned=original['device_id']
        selected=self.select(current,name,args,caller,pinned_device=pinned)
        if project.get('_route_context') and project['_route_context']!=selected['_route_context']:
            raise DevError('EXECUTION_PLAN_CHANGED','The source or execution settings changed before admission',409)
        if name=='routed_job_control':
            self.authorize_job_control(selected,args,caller)
        if project.get('_session_context'):
            selected['_session_context']=project['_session_context']
        name,args=self.prepare_execution(name,args,selected)
        return selected,name,args

    def revalidate(self,op,request,caller):
        if request['project'].get('_vps_context'):
            return self.runtime.vps.permission_error(request,op.get('project_id'),caller)
        if not request['project'].get('_route_context'):
            return None
        project=self.store.one('SELECT * FROM projects WHERE id=? AND space_id=?',(op['project_id'],caller.space_id))
        if not project:
            return 'The original project no longer exists in this workspace'
        try:
            current=self.select(project,op['tool'],request['args'],caller,pinned_device=op['device_id'])
        except DevError as exc:
            return exc.message
        if (current['_route_context']!=request['project']['_route_context'] or current['root']!=request['project']['root']
                or current['alias']!=request['project']['alias']):
            return 'The original source or execution plan changed; the operation was not redirected'
        return None

    def source_blocker(self,op):
        info=self.source_blocker_info(op)
        return info[0] if info else None

    def defer_for_source(self, op, now):
        """Delay only unsent work. Never extend its first-execution deadline."""
        if op['cancel_requested'] or (op['deadline'] and op['deadline'] <= now):
            return False
        blocker = self.source_blocker_info(op)
        if not blocker:
            if source_wait_details(op.get('transport_error')):
                self.store.execute('UPDATE operations SET transport_error=NULL WHERE id=?', (op['id'],))
            return False
        message, delay = (SOURCE_REVIEW, 15) if blocker[1] == 'needs_review' else (SOURCE_BUSY, 1)
        retry = now + delay
        if op['deadline']:
            retry = min(retry, op['deadline'])
        self.store.execute('UPDATE operations SET transport_error=?,next_attempt=? WHERE id=?',
                           (message, retry, op['id']))
        return True

    def release_source(self, identifier):
        """Recheck the actual blocker before releasing it, under the same transaction."""
        with self.store.transaction():
            waiting = self.store.all("""SELECT id,tool,created,attempts,route_context,args_summary
                FROM operations WHERE state='queued' AND attempts=0 AND route_context IS NOT NULL
                AND (transport_error=? OR transport_error=?)""", (SOURCE_REVIEW, LEGACY_REVIEW_PREFIX + identifier))
            for op in waiting:
                if self.source_blocker(op) == identifier:
                    self.store.db.execute('UPDATE operations SET next_attempt=0,transport_error=NULL WHERE id=?',
                                          (op['id'],))
            self.store.db.execute('UPDATE operations SET source_lock_released=1 WHERE id=?', (identifier,))
            self.runtime.wake_delivery()

    def source_blocker_info(self,op):
        if not op.get('route_context') or op.get('attempts') or op['tool']=='routed_job_control':
            return None
        if op['tool']=='session' and json.loads(op.get('args_summary') or '{}').get('operation') in SESSION_CONTROL_OPERATIONS:
            # Authenticated controls must reach their original process even while
            # its command holds a source claim. They never select a new target.
            return None
        context=json.loads(op['route_context'])
        if not context.get('source_key'):
            return None
        # Shared bytes can be bound by multiple workspaces. Coordinate by source
        # identity, not workspace ownership; never disclose the other private receipt.
        rows=self.store.all('''SELECT id,tool,state,route_context,args_summary FROM operations
            WHERE id<>? AND source_lock_released=0 AND route_context IS NOT NULL
            AND (created<? OR (created=? AND id<?))
            AND state IN ('queued','running','reconnecting','cancelling','needs_review') ORDER BY created,id''',
            (op['id'],op['created'],op['created'],op['id']))
        from shared.contracts import MUTATING,PROCESS_TOOLS
        for row in rows:
            if row['tool']=='routed_job_control' or (row['tool']=='session' and json.loads(row.get('args_summary') or '{}').get('operation') in SESSION_CONTROL_OPERATIONS):
                continue
            other=json.loads(row['route_context'])
            if context['source_key']!=other.get('source_key'):
                continue
            path_type=PureWindowsPath if ':' in context['subpath'] or context['subpath'].startswith('\\\\') else PurePosixPath
            a,b=path_type(context['subpath']),path_type(other['subpath'])
            overlaps=a==b or a in b.parents or b in a.parents
            whole_source=(context['source_key'].startswith('pool:')
                          or context.get('family')=='test' or other.get('family')=='test')
            # A 1-mapping StoragePool has one Runner, whose explicit path/service claims
            # already coordinate concurrent commands. Multi-mapping pools and test plans
            # keep the mandatory source hold; uncertain outcomes hold overlapping bytes.
            if overlaps and (row['state']=='needs_review' or whole_source and (
                    op['tool'] in MUTATING|PROCESS_TOOLS or row['tool'] in MUTATING|PROCESS_TOOLS)):
                return row['id'],row['state']
        return None

    @staticmethod
    def require_protocol(connection):
        if getattr(connection,'workspace_protocol',0)!=1 or getattr(connection,'project_routing_protocol',0)!=1:
            raise DevError('WORKSPACE_RUNNER_REQUIRED','Update Hub and Runner together: workspace/source protocol 1 is required',409)

    def require_receipt(self,operation,principal):
        if operation.get('project_id'):
            require_access(self.store,principal,'read',project_id=operation['project_id'])
        context=json.loads(operation.get('route_context') or '{}')
        if context.get('vps_id'):
            self.runtime.vps.require(context['vps_id'],principal,'execute')
        # Original receipts are connection-private and reflect historical execution;
        # a changed default is not a reason to resolve or run another operation.

    def authorize_job_control(self,project,args,principal):
        original=self.runtime.operation_row(args['original_operation_id'],principal)
        if (original['tool']!='routed_exec' or original['project_id']!=project['id'] or original['device_id']!=project['device_id']
                or json.loads(original.get('route_context') or '{}')!=project['_route_context']
                or original['grant_id']!=principal.grant_id or original['owner_user_id']!=principal.user_id):
            raise DevError('RCH_ORIGINAL_SCOPE','RCH recovery must use the original connection, source, plan and launcher',403)

    def complete_control(self,operation,data):
        if (operation['tool']!='routed_job_control' or not data.get('command_ok')
                or (data.get('rch') or {}).get('terminal_acknowledged') is not True
                or not (data['rch'].get('identity') or {}).get('remote_build_id')):
            return
        original=self.store.one('SELECT * FROM operations WHERE id=?',(data.get('original_operation_id'),))
        if not original or any(original[k]!=operation[k] for k in ('project_id','device_id','grant_id','owner_user_id','route_context')):
            return
        self.release_source(original['id'])

    def tests(self,project,principal):
        require_access(self.store,principal,'read',project_id=project['id'])
        space,local,_,_=settings(self.store,project)
        recipes={r.name:r.model_dump() for r in space.tests}
        recipes.update({r.name:r.model_dump() for r in local.tests})
        plan=plan_hooks('test',{'provider':'device'},space.hooks,local.hooks)
        result = {'tests':list(recipes.values()),'provider':plan['provider'], 'hooks':plan['hooks'],
                'invocation':{'tool':'exec','action':'test','task':'<name>'},
                'direct':{'tool':'exec','action':'test','argv':['bash','scripts/test.sh']}}
        try:
            view = select_view(self.store, project, 'test')
            require_target_consent(self.store, principal, project, view)
            result['device_id'] = view['device_id']
        except DevError as exc:
            result['route_error'] = exc.code
        return result

    def test_routes(self, principal, project_id, proposed, *, validate_only=False, saved=False):
        """Resource management preview. Do not dispatch or query a Runner here."""
        if project_id:
            projects = [iam.project_in_space(self.store, principal, project_id)]
        else:
            # Future projects inherit these requirements too. A deny rule may
            # temporarily stop dispatch, but must not mask contradictory pins.
            # Keep existing settings readable so an admin can repair them.
            if not saved:
                requirements = [h for h in proposed.hooks if h.handler == 'require_rch']
                plan_hooks('test', {'provider': 'device'}, requirements)
            projects = self.store.all('SELECT * FROM projects WHERE space_id=? ORDER BY alias,id', (principal.space_id,))
        routes = []
        for project in projects:
            space, local, _, _ = settings(self.store, project)
            if project_id:
                local = proposed
            else:
                space = proposed
            row = {'id': project['id'], 'alias': project['alias']}
            routes.append(row)
            try:
                plan = plan_hooks('test', {'provider': 'device'}, space.hooks, local.hooks)
                row.update(provider=plan['provider'], hooks=plan['hooks'], rch=plan['rch'])
            except DevError as exc:
                if validate_only and exc.code != 'EXECUTION_HOOK_DENIED':
                    raise
                row.update(error=exc.code, message=exc.message, hooks=exc.details.get('hooks', []),
                           provider='denied' if exc.status == 403 else 'conflict')
                continue
            if validate_only:
                continue
            try:
                view = select_view(self.store, project, 'test')
            except DevError as exc:
                row.update(readiness='unavailable', message=exc.message)
                continue
            device = view['device_id']
            info = json.loads(self.store.one('SELECT info FROM devices WHERE id=?', (device,))['info'])
            status = info.get('rch_status', 'unverified') if plan['provider'] == 'rch' else 'device'
            row.update(device_id=device, device_name=view['device_name'],
                       readiness=status if self.runtime.online(device) else 'offline',
                       workspace=info.get('rch_workspace', 'default'))
            # Never share another connection's receipt through resource settings.
            last = self.store.one("""SELECT id,updated FROM operations WHERE space_id=? AND project_id=? AND device_id=?
                AND owner_user_id=? AND grant_id IS NULL AND tool='routed_exec' AND state IN ('succeeded','failed')
                AND json_extract(result,'$.data.provider')='rch'
                AND json_extract(result,'$.data.rch.terminal_acknowledged')=1
                AND json_extract(result,'$.data.rch.identity.remote_build_id')>0 ORDER BY updated DESC LIMIT 1""",
                (principal.space_id, project['id'], device, principal.user_id))
            if last:
                try:
                    self.runtime.operation_row(last['id'], principal, status_only=True)
                except DevError:
                    continue
                row['last_verified'] = last
        return routes

    def options(self,project,principal,action='shell'):
        return execution_options(self.store,self.runtime,principal,project,action)
