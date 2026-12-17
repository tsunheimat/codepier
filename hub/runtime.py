from __future__ import annotations

import asyncio
from dataclasses import replace
import contextlib
import json
import os
import re
import time
import unicodedata
import uuid
from hub.access_profiles import effective_grant, refresh_profile_principal, current_profile, access_context
from hub.permissions import require_access, project_scopes, principal_grant
from hub import iam
from hub.builtin_agent import is_builtin_device, require_external_device
from hub.builtin_roots import load_settings
from shared.workspace_tools import WORKSPACE_TOOLS
from hub.principal import Principal, refresh_principal
from hub.dispatch_plan import DeferredCall
from shared.config import RuntimeConfig
from shared.rch_result import rch_test_status

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from hub.store import Store
from hub.computer_approvals import ComputerApprovals
from shared.computer_diagnostics import safe_detail
from hub.diagnostics import Diagnostics
from hub.call_log import operation_summary
from hub.artifacts import ArtifactService
from hub.native_cli import NativeService
from shared.agent_lifecycle import DEVICE_ACTIONS, public_management
from shared.runner_settings import SETTINGS_TOOL
from hub.runner_settings import require_settings_access
from shared.contracts import TOOLS, PROCESS_TOOLS, MUTATING, OPERATION_WAIT_SECONDS, OPERATION_OUTPUT_LIMIT
from shared.computer_contracts import COMPUTER_TOOLS
from shared.computer_media import scrub_expired, purge_database
from shared.crypto import SecureChannel, digest, token
from shared.util import DevError, safe_summary
from shared.tool_protocol import advertisement, catalog_digest, negotiate, require_compatible, validate_call_epoch, wire_version
from shared.execution_policy import POLICY_VERSION, DENIAL_MESSAGE, InvocationInspector, hub_blocks_codex, computer_denial

ACTIVE = {"queued", "running", "reconnecting", "cancelling"}
TERMINAL = {"succeeded", "failed", "cancelled", "needs_review", "interrupted"}


def alias_key(value: str):
    return unicodedata.normalize("NFKC", value).casefold()




def remote_codex_denial(name: str, args: dict, principal: Principal) -> str | None:
    """Inspect invocations, not mentions. Authentication decides the exemption."""
    if not hub_blocks_codex() or principal.admin:
        return None
    if name in {"shell_exec", "exec"} and InvocationInspector(env=args.get("env")).shell(args.get("command", "")):
        return DENIAL_MESSAGE
    if computer_denial(name, args):
        return "MCP 不允许启动 Codex Computer Use；probe=false 静态状态和关闭现有会话仍可使用"
    return None


class Connection:
    def __init__(self, socket: WebSocket, channel: SecureChannel):
        self.socket, self.channel = socket, channel
        self.lock = asyncio.Lock()
        self.last_seen = time.time()
        self.journal_id = None
        self.protocol = 1
        self.cancel_pending_protocol = 0
        self.unusable = False
        self.device_secret = None
        self.local_revision = None
        self.native_protocol = 0
        self.native_chat_protocol = 0
        self.native_security_protocol = 0
        self.tool_protocol = None
        self.project_routing_protocol = 0
        self.workspace_protocol = 0

    async def send(self, body):
        # A half-open peer must not hold the scheduler/send lock indefinitely.
        async with self.lock:
            if self.unusable:
                raise ConnectionError("Authenticated channel is no longer usable")
            try:
                await asyncio.wait_for(self.socket.send_text(self.channel.pack(body)), 4)
            except BaseException:
                self.unusable = True
                # pack advanced its sequence number. Never reuse this channel after
                # an ambiguous send: reconnect and replay the *operation*, not ciphertext.
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.socket.close(code=1011), 1)
                raise


class Runtime:
    def __init__(self, store: Store):
        self.store = store
        from hub.project_routing import ProjectRouting
        self.routing = ProjectRouting(self)
        from hub.workspace_resources import WorkspaceResources
        self.workspace_resources = WorkspaceResources(self)
        from hub.execution_sessions import ExecutionSessions
        self.execution_sessions = ExecutionSessions(self)
        from hub.operation_output import OperationOutput, output_window
        self.operation_output = OperationOutput(store)
        self._output_window = output_window
        self.builtin_agent = None
        self.gateway = None
        self._loop = None
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        from hub.integrations import HubIntegrations
        self.integrations = HubIntegrations(self)
        from hub.vps import VPSService
        self.vps = VPSService(self)
        from hub.conversations import ConversationRegistry
        self.conversations = ConversationRegistry(self)
        from hub.session_activity import SessionActivity
        self.session_activity = SessionActivity(self)
        self.diagnostics = Diagnostics(self)
        self.artifacts = ArtifactService(self)
        self.native = NativeService(self)
        self.connections: dict[str, Connection] = {}
        self.futures: dict[str, asyncio.Future] = {}
        # Read waiters never own/cancel execution or retain a command's result.
        self.operation_waiters: dict[str, set[asyncio.Event]] = {}
        self.watchers: set[asyncio.Queue] = set()
        self.dispatch_lock = asyncio.Lock()
        self.delivery_slots = asyncio.Semaphore(8)
        self.stopping = False
        self.wake = asyncio.Event()
        self.worker = None
        self.computer_cleanup_at = 0.0
        self.computer_approvals = ComputerApprovals(self)
        config = RuntimeConfig.from_env()
        self.queue_seconds = config.queue_seconds
        self.wait_seconds = config.wait_seconds
        self.retry_seconds = config.retry_seconds

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self.stopping = False
        # Requests and their IDs are durable; restarting the Hub is not a task failure.
        await self.store.run(self.store.execute, "UPDATE operations SET state='reconnecting',next_attempt=0,transport_error='Hub restarted; reconciling with Agent' WHERE state IN ('running','reconnecting','cancelling') AND payload IS NOT NULL")
        await self.store.run(self.store.execute, "UPDATE operations SET state='needs_review',error='Durable operation payload is missing; inspect its original outcome' WHERE state IN ('queued','running','reconnecting','cancelling','unknown','interrupted') AND payload IS NULL AND result IS NULL")
        self.worker = asyncio.create_task(self.delivery_loop(), name="durable-delivery")

    def on_loop(self, callback, *args):
        loop = self._loop or self.store._event_loop
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if loop is None or current is loop:
            callback(*args)
        elif not loop.is_closed():
            loop.call_soon_threadsafe(callback, *args)

    def wake_delivery(self):
        self.store.after_commit(lambda: self.on_loop(self.wake.set))

    def publish(self, kind: str, data=None, *, audience=None):
        self.store.after_commit(lambda: self.on_loop(self._publish, kind, data, audience))

    @staticmethod
    def _signal_owner(owner, callback, *args):
        loop = owner.get_loop() if hasattr(owner, "get_loop") else getattr(owner, "_loop", None)
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if loop is None or current is loop:
            callback(*args)
        elif not loop.is_closed():
            loop.call_soon_threadsafe(callback, *args)

    @staticmethod
    def _enqueue(q, message):
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(message)

    def _publish(self, kind: str, data=None, audience=None):
        message = {"type": kind, "at": time.time(), "data": data or {}}
        if audience is not None:
            message['_audience'] = audience  # Server-only routing; stripped by SSE.
        for q in list(self.watchers):
            self._signal_owner(q, self._enqueue, q, message)

    def online(self, device_id: str):
        connection = self.connections.get(device_id)
        return bool(connection and not connection.unusable and time.time() - connection.last_seen < 45 and self.connection_authorized(device_id, connection))

    def connection_authorized(self, device_id, connection):
        device = self.store.one("SELECT id,enabled,secret,owner_user_id FROM devices WHERE id=?", (device_id,))
        if not (iam.device_identity_active(self.store, device) and
                (getattr(connection, "device_secret", None) is None or connection.device_secret == device["secret"])):
            return False
        try:
            builtin = is_builtin_device(self.store, device_id)
            revision = getattr(connection, "local_revision", None)
            if builtin:
                return type(revision) is int and revision == load_settings(self.store)["revision"]
            return revision is None
        except DevError:
            return False

    def _detach_fence(self, device_id, connection):
        if self.connections.get(device_id) is not connection:
            return False
        self.connections.pop(device_id, None)
        connection.unusable = True
        return True

    def _record_disconnect(self, device_id, connection):
        self.computer_approvals.drop(connection)
        with contextlib.suppress(Exception):
            self.store.execute("UPDATE operations SET state='reconnecting',transport_error='Agent disconnected; durable recovery pending',next_attempt=0 WHERE device_id=? AND state IN ('running','cancelling')", (device_id,))
        self.publish("device", {"id": device_id, "online": False})

    def detach_connection(self, device_id, connection):
        if not self._detach_fence(device_id, connection):
            return False
        self._record_disconnect(device_id, connection)
        return True

    async def detach(self, device_id, connection):
        if not self._detach_fence(device_id, connection):
            return False
        await self.store.run(self._record_disconnect, device_id, connection)
        return True

    async def disconnect_device(self, device_id, reason):
        connection = self.connections.get(device_id)
        if connection:
            # Fence admission and late events before awaiting the close handshake.
            await self.detach(device_id, connection)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(connection.socket.close(code=4003, reason=reason), 2)

    def grant_principal(self,grant_id):
        row=self.store.one('SELECT * FROM grants WHERE id=? AND revoked=0',(grant_id,))
        if not row:
            raise DevError('INVALID_TOKEN','Connection revoked',401)
        scopes,projects,_=effective_grant(self.store,row)
        return Principal('mcp:'+row['id']+':'+row['label'],row['user_id'],scopes,projects,
                         grant_id=row['id'],profile_id=row['profile_id'],space_id=row['space_id'],
                         identity_id=row['identity_id'],user_epoch=row['user_epoch'])

    def authorize(self,principal,action,*,project_id=None,device_id=None,creation=None):
        if device_id is not None:
            iam.require_device(self.store,principal,device_id,creation=creation)
        return require_access(self.store,principal,action,project_id=project_id,device_id=device_id,
                              source_id=creation.get('source_id') if creation else None)

    def visible_project(self, p: dict, principal: Principal):
        return p.get("space_id") == principal.space_id and (principal.admin or "*" in principal.projects or p["id"] in principal.projects)

    @iam.read_decision
    def project(self,value:str,principal:Principal):
        row=self.store.one('SELECT * FROM projects WHERE space_id=? AND id=?',(principal.space_id,value))
        if not row:
            row=self.store.one('SELECT * FROM projects WHERE space_id=? AND alias_key=?',(principal.space_id,alias_key(value)))
        if not row:
            raise DevError('PROJECT_NOT_FOUND','Project is not provided by this authenticated connection',404)
        self.authorize(principal,'read',project_id=row['id'])
        return self.routing.hydrate(row,principal)

    def project_public(self,project):
        # Ordinary discovery does not publish execution alternatives or require
        # the model to understand the workspace's resource/mapping abstraction.
        from hub.workspace_sources import resolve_shell
        try:
            resolve_shell(self.store,project)
            shell_enabled=True
        except DevError:
            shell_enabled=False
        return {k:project[k] for k in ('id','alias','description','mode','allow_tasks')} | {
            'root':project.get('logical_root',''),'online':bool(project.get('device_enabled') and self.online(project.get('device_id',''))),
            'source_bound':bool(project.get('source_bound',False)),'shell_enabled':shell_enabled,
            'version':project.get('version',1),
            **({'source_error':project['source_error']} if project.get('source_error') else {})}

    def project_linked_vps(self, project_id: str, principal: Principal) -> list[dict]:
        try:
            rows = self.vps.list({'project': project_id}, principal)['vps']
        except DevError:
            return []
        return [
            {
                'id': v['id'],
                'name': v['name'],
                'host_alias': v['host_alias'],
                'target': v['target'],
                'online': v['online'],
                'can_execute': v['can_execute'],
                'status': v['status'],
                **({'execution_blocker': v['execution_blocker']} if v.get('execution_blocker') else {}),
            }
            for v in rows
        ]

    def project_panel_fields(self, row: dict, hydrated: dict, principal: Principal) -> dict:
        vps_ids = [
            r['vps_id']
            for r in self.store.all(
                '''SELECT vp.vps_id FROM vps_projects vp
                   JOIN space_vps v ON v.id=vp.vps_id AND v.space_id=vp.space_id
                   WHERE vp.space_id=? AND vp.project_id=? AND v.enabled=1
                   ORDER BY v.name_key,v.id''',
                (principal.space_id, row['id']),
            )
        ]
        return {
            'source_id': row['source_id'],
            'subpath': row['subpath'],
            'device_id': hydrated.get('device_id', ''),
            'device_name': hydrated.get('device_name', ''),
            'vps_ids': vps_ids,
            'linked_vps': self.project_linked_vps(row['id'], principal),
        }

    @iam.read_decision
    def list_projects(self,principal:Principal):
        principal=refresh_principal(self.store,principal)
        if principal.space_id is None and not principal.grant_id:
            result=[]
            for scoped in iam.panel_workspaces(self.store,principal):
                space=self.store.one('SELECT id,label FROM spaces WHERE id=?',(scoped.space_id,))
                result.extend({**project,'workspace':space} for project in self.list_projects(scoped))
            return result
        result=[]
        for row in self.store.all('SELECT * FROM projects WHERE space_id=? ORDER BY alias_key,id',(principal.space_id,)):
            if 'read' not in project_scopes(self.store,principal,row['id']):
                continue
            hydrated=self.routing.hydrate(row,principal)
            projected=self.project_public(hydrated)
            if not principal.grant_id:
                projected.update(self.project_panel_fields(row,hydrated,principal))
            result.append(projected)
        return result

    @iam.read_decision
    def operation_row(self,identifier,principal,*,status_only=False):
        principal=refresh_principal(self.store,principal)
        # Waiting and disclosure checks need the persisted authorization
        # envelope, not large command output, result or encrypted payloads.
        # All the same current identity/resource checks run for both views.
        columns=('id,device_id,project_id,actor,grant_id,tool,args_summary,state,created,updated,'
            'space_id,owner_user_id,visibility,route_context,authorization_context,output_seq,'
            'attempts,cancel_requested,accepted_at') if status_only else '*'
        op=self.store.one('SELECT '+columns+' FROM operations WHERE id=?',(identifier,))
        if op and principal.space_id is None and not principal.grant_id:
            # Global panel lists have no mutable active workspace. The stored
            # receipt selects its workspace, then normal live membership and
            # private-owner/connection checks still decide whether it is visible.
            principal=iam.live_principal(self.store,replace(principal,space_id=op['space_id']))
        if not op or op.get('space_id')!=principal.space_id:
            raise DevError('NOT_FOUND','Operation not found',404)
        if principal.grant_id:
            if op['grant_id']!=principal.grant_id:
                raise DevError('NOT_FOUND','Operation belongs to another connection',404)
        elif op['owner_user_id']!=principal.user_id:
            if not principal.instance_admin:
                raise DevError('NOT_FOUND','Operation belongs to another owner',404)
        denied=self.permission_error(op,principal=principal,status_only=True)
        if denied:
            raise DevError('ACCESS_DENIED',denied,403,operation_id=identifier)
        self.integrations.disclosure_guard(op,principal)
        self.routing.require_receipt(op,principal)
        return op

    async def wait_operation(self, id: str, principal: Principal, seconds: int):
        event = asyncio.Event()
        waiters = self.operation_waiters.setdefault(id, set())
        waiters.add(event)
        try:
            # Register before checking the durable state so completion cannot
            # fall between the check and subscription. Reauthorize on return.
            row = await self.store.run(self.operation_row, id, principal, status_only=True)
            if seconds > 0 and not self.stopping and row["state"] in ACTIVE | {"unknown"}:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(event.wait(), seconds)
        finally:
            waiters.discard(event)
            if not waiters:
                self.operation_waiters.pop(id, None)

    def notify_operation(self, id: str):
        self.store.after_commit(lambda: self.on_loop(self._notify_operation, id))

    def _notify_operation(self, id: str):
        for event in self.operation_waiters.get(id, ()):
            self._signal_owner(event, event.set)

    @staticmethod
    def operation_next_call(id: str, *, pending: bool, after_output_seq=None, fetch_result=False):
        if not pending and not fetch_result:
            return None
        args = {"operation_id": id, "include_output": True, "include_result": True,
                "output_limit": OPERATION_OUTPUT_LIMIT}
        if pending:
            args["wait_seconds"] = OPERATION_WAIT_SECONDS
            if after_output_seq is not None:
                args["after_output_seq"] = after_output_seq
        return {"name": "operations_wait" if pending else "operations_get", "arguments": args}

    def operation(self, id: str, principal: Principal, view: dict | None = None):
        row = self.operation_row(id, principal)
        result = dict(row)
        result.pop('authorization_context',None)
        if row['tool'] in {'routed_exec', 'routed_job_control'}:
            plan = json.loads(row.get('authorization_context') or '{}').get('_execution_plan', {})
            result['configured_provider'] = plan.get('provider')
        if principal.grant_id:
            result.pop('space_id',None)
            result.pop('owner_user_id',None)
        options = view or {}
        include_result = options.get("include_result", True)
        include_output = options.get("include_output", True)
        unchanged = options.get("after_output_seq") is not None and options["after_output_seq"] == row["output_seq"]
        include_output = include_output and not unchanged
        limit = options.get("output_limit", 131072)
        result["args_summary"] = json.loads(row["args_summary"]) if row["args_summary"] else None
        if include_result:
            result["result"] = json.loads(row["result"]) if row["result"] else None
            if isinstance(result["result"], dict):
                result["result"].pop("trace", None)
                if (row["tool"] in COMPUTER_TOOLS or row["tool"] in {"browser_open", "browser_snapshot", "browser_action", "browser_close"}):
                    scrub_expired(result["result"])
            data = (result["result"] or {}).get("data")
            if isinstance(data, dict) and row.get("tool") == "open_workspace" and row.get("project_id"):
                scoped = principal if principal.space_id else replace(principal, space_id=row["space_id"])
                linked = self.project_linked_vps(row["project_id"], scoped)
                data["project_vps"] = linked
                if isinstance(data.get("context"), dict) and isinstance(data["context"].get("execution"), dict):
                    data["context"]["execution"]["project_vps"] = linked
            if isinstance(data, dict) and "output" in data:
                original = data["output"]
                if not include_output:
                    data.pop("output")
                    data["output_omitted"] = True
                elif isinstance(original, str):
                    data["output"] = original[-limit:] if limit else ""
                    data["output_truncated"] = bool(data.get("output_truncated") or len(original) > limit)
        else:
            result.pop("result", None)
            result["result_omitted"] = True
        output = self.operation_output.read_text(row)
        output_offset = options.get("output_offset")
        result["output_chars"] = len(output)
        if include_output:
            sliced, start = self._output_window(output, limit, output_offset)
            result["output"] = sliced
            truncated = start > 0 or (start + len(sliced)) < len(output)
            result["output_truncated"] = truncated
            if output_offset is not None or truncated:
                import hashlib
                result["output_range"] = {"start": start, "end": start + len(sliced), "total_chars": len(output)}
                result["output_original_sha256"] = hashlib.sha256(output.encode("utf-8")).hexdigest()
                if start + len(sliced) < len(output):
                    result["output_next"] = {"output_offset": start + len(sliced), "output_limit": limit}
        else:
            result.pop("output", None)
            result["output_omitted"] = True
            result["output_unchanged"] = unchanged
        for key in ("fingerprint", "idem", "payload", "journal_id", "sealed_output", "terminal_output_chars"):
            result.pop(key, None)
        result["operation_id"] = id
        result["pending"] = row["state"] in ACTIVE or row["state"] == "unknown"
        result["next"] = "operations_wait" if result["pending"] else None
        result["retry_after_seconds"] = 2 if result["pending"] else None
        result["elapsed_seconds"] = round(max(0, (time.time() if result["pending"] else row["updated"]) - row["created"]), 1)
        # Only advance the log cursor after delivering output (or confirming a
        # cursor the caller already has); compact status reads must not skip it.
        cursor = row["output_seq"] if include_output and limit > 0 or unchanged else options.get("after_output_seq")
        result["next_call"] = self.operation_next_call(id, pending=result["pending"], after_output_seq=cursor,
                                                       fetch_result=not include_result and bool(row["result"]))
        return result

    def list_operations(self, args, principal):
        principal = refresh_profile_principal(self.store, principal)
        clause, values = iam.private_sql(principal)
        clauses = [clause]
        if not principal.admin and '*' not in principal.projects:
            clauses.append('(project_id IS NULL OR project_id IN (%s))' % (','.join('?' for _ in principal.projects) or 'NULL'))
            values.extend(principal.projects)
        if args["project"]:
            clauses.append("project_id=?")
            values.append(self.project(args["project"], principal)["id"])
        for key, column in (("state", "state"), ("tool", "tool"), ("idempotency_key", "idem")):
            if args[key]:
                clauses.append(column + "=?")
                values.append(args[key])
        if args["before_created"] is not None:
            clauses.append("created<?")
            values.append(args["before_created"])
        sql = "SELECT id,project_id,tool,state,created,updated,attempts,accepted_at,cancel_requested,error,route_context FROM operations"
        rows = self.store.all(sql + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY created DESC LIMIT ?", (*values, args["limit"] + 1))
        visible = []
        for row in rows[:args['limit']]:
            try:
                self.routing.require_receipt(row, principal)
            except DevError:
                continue
            visible.append({key: value for key, value in row.items() if key != 'route_context'})
        return {"operations": visible, "next_before_created": rows[args["limit"]-1]["created"] if len(rows) > args["limit"] else None}

    async def invoke(self, name: str, raw: dict, principal: Principal):
        from hub.resource_context import tool_context
        principal = await self.store.run(tool_context, self.store, principal, name, raw)
        context = iam.audit_context.set((self.store, principal.actor, principal.space_id, principal.user_id))
        try:
            return await self._invoke_async(name, raw, principal)
        finally:
            iam.audit_context.reset(context)

    async def _invoke_async(self, name: str, raw: dict, principal: Principal):
        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.get_running_loop()
        from shared.query_contracts import QUERY_TOOLS
        if name in QUERY_TOOLS:
            from hub.core_tools import invoke_query
            return await invoke_query(self, name, raw, principal)
        from shared.core_contracts import CORE_FACADES, CORE_ACTIONS
        if name in CORE_FACADES or name in CORE_ACTIONS and raw.get('operation', 'file') != 'file':
            from hub.core_tools import invoke as invoke_core
            return await invoke_core(self, name, raw, principal)
        prepared = await self.store.run(self._invoke, name, raw, principal)
        if not isinstance(prepared, DeferredCall):
            return prepared
        if prepared.action == "project_create":
            return await self.project_creator(prepared.arguments, principal)
        if prepared.action == "cancel":
            return await self.cancel(prepared.arguments["operation_id"], principal)
        if prepared.action == "wait":
            args = prepared.arguments
            await self.wait_operation(args["operation_id"], principal, args["wait_seconds"])
            return await self.store.run(self._read_after_wait, args, principal)
        receipt = await self.dispatch(name, prepared.arguments, prepared.project, principal, background=name in PROCESS_TOOLS)
        if name in {'exec','session'} and receipt.get('pending') and prepared.arguments['yield_seconds']:
            await self.wait_operation(receipt['operation_id'], principal, prepared.arguments['yield_seconds'])
            return await self.store.run(self._read_after_wait, {'operation_id': receipt['operation_id'], 'output_limit': 8000}, principal)
        return receipt

    def _read_after_wait(self, args, principal):
        principal = refresh_principal(self.store, principal)
        result = self.operation(args["operation_id"], principal, args)
        self.store.audit(principal.actor, "operations_wait", args["operation_id"])
        return result

    def _invoke(self, name: str, raw: dict, principal: Principal):
        principal = refresh_principal(self.store, principal)
        tool = TOOLS.get(name)
        if not tool:
            raise DevError("UNKNOWN_TOOL", "不存在此工具", 404)
        if tool.scope not in principal.scopes:
            self.store.audit(principal.actor, name, status="denied", detail={"reason": "scope"})
            code = 'WORKSPACE_POLICY_DENIED'
            raise DevError(code, f"This connection lacks  {tool.scope} 权限", 403, required_scope=tool.scope)
        try:
            args = tool.model.model_validate(raw).model_dump()
            if args.get('workspace_id') == '': args.pop('workspace_id', None)
        except ValidationError as exc:
            issues = [{"field": ".".join(map(str, x["loc"])), "message": x["msg"]} for x in exc.errors()]
            raise DevError("INVALID_ARGUMENTS", json.dumps(issues, ensure_ascii=False)[:1500]) from exc
        codex_denial = remote_codex_denial(name, args, principal)
        if codex_denial:
            self.store.audit(principal.actor, name, args.get("project", ""), status="denied",
                             detail={"reason": "remote_codex_policy"})
            raise DevError("CODEX_REMOTE_DISABLED", codex_denial, 403)
        if name in {'get_profile', 'get_access_context'}:
            self.authorize(principal, name)
        elif name == 'projects_create':
            require_access(self.store, principal, 'projects.create', source_id=args['source_id'])
            return DeferredCall("project_create", args, None)
        elif name == 'sources_list':
            folders=[]
            for folder in self.store.all('SELECT id,name FROM space_sources WHERE space_id=? AND enabled=1 ORDER BY name,id',(principal.space_id,)):
                try:
                    require_access(self.store,principal,'read',source_id=folder['id'])
                except DevError:
                    continue
                folders.append(folder)
            return {'sources':folders}
        elif name in {'artifacts_list','diagnostics_get'} and principal.space_id is None and not principal.grant_id:
            # A logged-in panel overview has no ambient workspace. These two
            # read-only aggregators enumerate live memberships and recheck each
            # returned resource and its exact Folder mapping themselves.
            # MCP Connections still follow the bound-workspace gate below.
            pass
        else:
            self.authorize(principal,'read')
            if args.get('project') and not (name in {'exec','session','vps_artifact_stage','vps_tmux_probe'} and args.get('target','agent')!='agent'):
                scoped_project=self.project(args['project'],principal)
                self.authorize(principal,tool.scope,project_id=scoped_project['id'])
        from shared.integration_contracts import ADMIN_TOOLS, REMOTE_TOOLS as INTEGRATION_REMOTE_TOOLS
        if name in ADMIN_TOOLS and not principal.admin:
            raise DevError('OWNER_REQUIRED', '此操作只允许面板主理人执行', 403)
        if name == 'readiness_get' and principal.grant_id:
            raise DevError('UNKNOWN_TOOL', 'readiness_get 仅用于管理面板，不对 MCP 连接开放', 404)
        if name == 'activity_list':
            return self.integrations.activity(args, principal)
        if name == "get_profile":
            result = current_profile(self.store, principal)[0]
        elif name == "get_access_context":
            result = access_context(self.store, principal)
            from hub.client_connections import effective_access
            result['resource_permissions'] = effective_access(self, principal)
        elif name in {'get_execution_options','project_tests_list'}:
            project=self.project(args['project'],principal)
            result=self.routing.options(project,principal,args.get('action','shell')) if name=='get_execution_options' else self.routing.tests(project,principal)
        elif name=='session':
            project=self.execution_sessions.prepare(args,principal)
            return DeferredCall('dispatch',args,project)
        elif name == "projects_list":
            result = {"projects": self.list_projects(principal)}
        elif name == "vps":
            result = self.vps.list(args, principal)
        elif name == 'conversations':
            result = self.conversations.invoke(args, principal)
        elif name == "projects_resolve":
            result = self.project_public(self.project(args["project"], principal))
        elif name == 'workspace_status':
            from hub.workspace_status import workspace_status
            result = workspace_status(self, args, principal)
        elif name == "diagnostics_get":
            result = self.diagnostics.get(args, principal)
        elif name == "operations_trace":
            result = self.diagnostics.trace(args, principal)
        elif name == "artifacts_get":
            result = self.artifacts.get(args, principal)
        elif name == "artifacts_list":
            result = self.artifacts.list(args, principal)
        elif name == "operations_list":
            result = self.list_operations(args, principal)
        elif name in {"operations_get", "operations_wait"}:
            if name == "operations_wait":
                return DeferredCall("wait", args)
            result = self.operation(args["operation_id"], principal, args)
        elif name == "operations_cancel":
            return DeferredCall("cancel", args)
        else:
            if name == 'vps_artifact_stage':
                artifact_row, _ = self.artifacts.row(args['artifact_id'], principal)
                project = self.vps.execution_project({**args, 'project': ''}, principal)
                if artifact_row['device_id'] != project['device_id']:
                    raise DevError('VPS_STAGE_CROSS_RUNNER', 'Artifact snapshot resides on a different Runner than the saved VPS connection', 409)
                project['_stage_artifact'] = {
                    'artifact_id': artifact_row['id'],
                    'sha256': artifact_row['sha256'],
                    'bytes': artifact_row['bytes'],
                    'name': artifact_row['name'],
                    'root': artifact_row['root'],
                }
            elif name in {'exec', 'vps_tmux_probe'} and args.get('target','agent')!='agent':
                project=self.vps.execution_project({**args, 'project': ''} if name == 'vps_tmux_probe' else args,principal)
            else:
                pinned=None
                if name=='routed_job_control':
                    pinned=self.operation_row(args['original_operation_id'],principal)['device_id']
                project=self.routing.select(self.project(args['project'],principal),name,args,principal,pinned_device=pinned)
            if name == "routed_job_control":
                self.routing.authorize_job_control(project, args, principal)
            if name in MUTATING and name != "computer_session_close" and project["mode"] != "write":
                raise DevError("READ_ONLY", "面板中的这个项目设为只读", 403)
            if name in PROCESS_TOOLS and not project["allow_tasks"]:
                raise DevError("TASKS_DISABLED", "面板中的这个项目没有允许执行任务", 403)
            if name in (COMPUTER_TOOLS | INTEGRATION_REMOTE_TOOLS | {"open_workspace", "show_changes", "apply_patch", "skills_list", "skills_read", "agent_diagnostics", "artifacts_register", "searches_start", "searches_get", "searches_cancel", "code_symbols"}) and self.online(project["device_id"]):
                device=self.store.one("SELECT info FROM devices WHERE id=?",(project["device_id"],))
                capabilities=json.loads(device["info"]).get("capabilities") if device else None
                if isinstance(capabilities,list) and name not in capabilities:
                    raise DevError("AGENT_UPGRADE_REQUIRED","在线 Agent 未报告此工具能力；先用 diagnostics_get 核对版本，不要重复提交命令",409)
            if name in {"searches_get", "searches_cancel"}:
                source=self.operation(args["search_id"],principal,{"include_output":False})
                data=(source.get("result") or {}).get("data") or {}
                if source["tool"]!="searches_start" or source["project_id"]!=project["id"] or source["device_id"]!=project["device_id"]:
                    raise DevError("SEARCH_NOT_FOUND","搜索不属于当前项目和授权",404)
                source_workspace=(source.get('args_summary') or {}).get('workspace_id','')
                if source_workspace != args.get('workspace_id',''):
                    raise DevError('SEARCH_MAPPING_CHANGED','搜索属于另一工作目录，请使用原 workspace_id',409)
                if not source_workspace and data.get("project_root")!=project["root"]:
                    raise DevError("SEARCH_MAPPING_CHANGED","搜索尚未就绪或项目路径已变化，先核对原操作",409)
            if name == "artifacts_register" and args["source_operation_id"]:
                source=self.operation(args["source_operation_id"],principal,{"include_output":False,"include_result":False})
                if source["project_id"]!=project["id"] or source["device_id"]!=project["device_id"] or source["state"]!="succeeded":
                    raise DevError("ARTIFACT_SOURCE_INVALID","来源操作必须是同项目、同设备的真实成功操作",409)
            if name == "computer_session_close" and args.get("force") and not principal.instance_admin:
                raise DevError("COMPUTER_FORCE_DENIED", "只有面板管理员可以强制停止其他会话", 403)
            return DeferredCall("dispatch", args, project)
        self.store.audit(principal.actor, name, args.get("project", args.get("operation_id", "")))
        return result

    async def cancel(self, id, principal):
        async with self.dispatch_lock:
            return await self.store.run(self._cancel, id, principal)

    def _cancel(self, id, principal):
        principal = refresh_principal(self.store, principal)
        op = self.operation(id, principal)
        if op['project_id']:
            self.authorize(principal, 'execute', project_id=op['project_id'])
        if not op["pending"]:
            return {"operation_id": id, "state": op["state"], "cancel_requested": False}
        if op["tool"] in DEVICE_ACTIONS:
            raise DevError("NOT_CANCELLABLE", "Agent 生命周期操作不能在准备或交接过程中取消；请等待结果后再处理", 409)
        cancellable_reads = {'read', 'fs_tree', 'fs_read', 'fs_read_many', 'fs_search', 'project_context', 'project_knowledge_query', 'vps_tmux_probe'}
        if op["tool"] not in PROCESS_TOOLS | cancellable_reads | {'vps_artifact_stage'} and op["attempts"]:
            raise DevError("NOT_CANCELLABLE", "已投递的文件操作不能中途撤销；可在完成后使用备份恢复")
        # The Agent atomically cancels accepted jobs still waiting for resources.
        # A read already executing may instead finish; never claim it was stopped
        # until the durable Agent result confirms cancellation.
        self.store.execute("UPDATE operations SET cancel_requested=1,next_attempt=0 WHERE id=?", (id,))
        if not op["attempts"]:
            self.complete(op, {"ok": False, "error": {"code": "CANCELLED", "message": "操作尚未投递，已取消"}})
        else:
            self.store.execute("UPDATE operations SET state='cancelling',updated=? WHERE id=?", (time.time(), id))
        self.store.audit(principal.actor, "operations_cancel", id, detail={"cancel_requested": True, "durable": True})
        self.wake_delivery()
        return {"operation_id": id, "cancel_requested": True, "state": self.store.one("SELECT state FROM operations WHERE id=?", (id,))["state"], "next": "operations_wait"}

    async def dispatch_device_action(self, name: str, args: dict, device_id: str, principal: Principal):
        project = await self.store.run(self._device_action_project, name, args, device_id, principal)
        return await self.dispatch(name, args, project, principal, background=True)

    def _device_action_project(self, name: str, args: dict, device_id: str, principal: Principal):
        if getattr(self, "panel_maintenance", None):
            self.panel_maintenance.guard()
        principal = refresh_profile_principal(self.store, principal)
        if name not in DEVICE_ACTIONS or principal.grant_id:
            raise DevError("INSUFFICIENT_SCOPE", "Agent 生命周期只能由有设备管理权限的面板用户操作", 403)
        iam.require_device(self.store, principal, device_id, manage=True)
        require_external_device(self.store, device_id)
        device = self.store.one("SELECT id,name,enabled,info FROM devices WHERE id=?", (device_id,))
        if not device:
            raise DevError("NOT_FOUND", "设备不存在", 404)
        if not device["enabled"]:
            raise DevError("DEVICE_DISABLED", "设备已停用；启用并重新上线后再管理 Agent", 409)
        if not self.online(device_id):
            raise DevError("DEVICE_OFFLINE", "设备当前离线；生命周期操作不会排队等待未知时间，请上线后重试", 409)
        try:
            info = json.loads(device["info"] or "{}")
        except (TypeError, ValueError):
            info = {}
        actions = info.get("device_actions") if isinstance(info, dict) else None
        management = info.get("management") if isinstance(info, dict) else None
        if not isinstance(actions, list) or name not in actions:
            reason = management.get("reason") if isinstance(management, dict) else ""
            if not isinstance(reason, str) or not reason:
                reason = "当前在线 Agent 版本尚未声明安全生命周期能力；请先重新执行一次安装命令升级基础组件"
            raise DevError("AGENT_UPGRADE_REQUIRED", reason, 409)
        project = {"id": None, "alias": "", "root": "", "mode": "write", "allow_tasks": False,
                   "device_id": device_id}
        return project

    async def dispatch(self, name: str, args: dict, project: dict, principal: Principal, background=False):
        project, name, args = await self.store.run(self.routing.before_admission, project, name, args, principal)
        background = background or name in PROCESS_TOOLS
        async with self.dispatch_lock:
            id, completed = await self.store.run(self._admit_operation, name, args, project, principal, background)
            if completed is not None:
                return await self.store.run(self.authorized_result, id, completed, principal)
            future = self.futures.get(id)
            if future is None:
                future = asyncio.get_running_loop().create_future()
                self.futures[id] = future
                expiry = asyncio.get_running_loop().call_later(30, self.expire_waiter, id, future)
                # Completed reads can hold multi-MiB results. Release the timer's
                # future reference promptly rather than retaining every result
                # for the full receipt-waiter lifetime.
                future.add_done_callback(lambda done, handle=expiry: handle.cancel())
        self.wake_delivery()
        # Offline and long task submissions return a durable receipt immediately.
        if not background and await self.store.run(self.online, project["device_id"]):
            try:
                result = await asyncio.wait_for(asyncio.shield(future), timeout=self.wait_seconds)
                return await self.store.run(self.authorized_result, id, result, principal)
            except asyncio.TimeoutError:
                pass
        return await self.store.run(self._pending_receipt, id, principal)

    def _pending_receipt(self, id, principal):
        with iam.read_scope(self.store):
            try:
                self.operation_row(id, principal, status_only=True)
            except DevError as exc:
                raise DevError(exc.code, exc.message, exc.status, operation_id=id) from exc
            op = self.store.one("SELECT state,deadline,result,created,updated FROM operations WHERE id=?", (id,))
            if op["result"]:
                return self.authorized_result(id, json.loads(op["result"]), principal)
        pending = op["state"] in ACTIVE or op["state"] == "unknown"
        return {"operation_id": id, "pending": pending, "state": op["state"], "next": "operations_wait" if pending else None, "retry_after_seconds": 2 if pending else None,
                "next_call": self.operation_next_call(id, pending=pending),
                "elapsed_seconds": round(max(0, (time.time() if pending else op["updated"]) - op["created"]), 1),
                "deadline": op["deadline"], "note": "已持久保存。网络恢复后继续同一操作；请查询 operation_id，不要换新幂等键重复提交。"}

    def require_source_context(self,principal,project,tool):
        from hub.workspace_sources import select_view,fingerprint
        context=project.get('_source_context') or {}
        if tool!='fs_tree' or set(context)!={'source_id','view_hash','device_id'}:
            raise DevError('FOLDER_CONTEXT_REQUIRED','Only bounded folder browsing is allowed',403)
        require_access(self.store,principal,'read',source_id=context['source_id'])
        view=select_view(self.store,{'id':'','space_id':principal.space_id,'source_id':context['source_id'],'subpath':'.'})
        if (fingerprint(view)!=context['view_hash'] or view['device_id']!=context['device_id']
                or view['root']!=project['root'] or project.get('mode')!='read' or project.get('allow_tasks')):
            raise DevError('FOLDER_CONTEXT_CHANGED','The original folder view changed',409)
        return view['device_id']

    def _admit_operation(self,name,args,project,principal,background=False):
        with self.store.transaction():
            return self._admit_operation_transaction(name,args,project,principal,background)

    def _admit_operation_transaction(self, name: str, args: dict, project: dict, principal: Principal, background=False):
        principal = refresh_principal(self.store, principal)
        project, name, args = self.routing.before_admission(project, name, args, principal)
        is_drain_cleanup = name == "session" and args.get("operation") == "close"
        if getattr(self, "panel_maintenance", None) and not is_drain_cleanup:
            self.panel_maintenance.guard()
        idem = args.get("idempotency_key")
        if name == "tasks_list" and not idem:
            # Resolve alias casing before identifying an unkeyed metadata query.
            args = {**args, "project": project["alias"]}
        principal = refresh_profile_principal(self.store, principal)
        if name == SETTINGS_TOOL:
            from shared.runner_settings import RunnerSettingsRequest
            args = RunnerSettingsRequest.model_validate(args).model_dump()
            require_settings_access(self, principal, project['device_id'])
        elif name in DEVICE_ACTIONS:
            if principal.grant_id:
                raise DevError('INSUFFICIENT_SCOPE', 'MCP 不允许设备生命周期操作', 403)
            iam.require_device(self.store, principal, project['device_id'], manage=True)
            require_external_device(self.store, project['device_id'])
        elif project.get('_session_context'):
            self.execution_sessions.validate(principal,project)
        elif project.get('_vps_context'):
            self.vps.require(project['_vps_context']['id'],principal,'execute')
        elif project.get('_validation_context'):
            device=self.workspace_resources.require_validation(principal,project,name)
            if device!=project['device_id']:
                raise DevError('VALIDATION_TARGET_CHANGED','Validation must use its original device',403)
        elif project.get('_source_context'):
            self.require_source_context(principal,project,name)
        elif project.get('id'):
            self.authorize(principal,TOOLS[name].scope,project_id=project['id'])
        else:
            raise DevError('RESOURCE_CONTEXT_REQUIRED','Operations require an explicit workspace resource or trusted inventory intent',403)
        snapshot = {k: project[k] for k in ("id", "alias", "root", "mode", "allow_tasks", "_route_context", "_execution_plan", "_source_boundary", "_validation_context", "_source_context", "_vps_context", "_session_context", "_stage_artifact") if k in project}
        if (project.get('_source_boundary') or project.get('_vps_context') or project.get('_session_context')) and self.online(project['device_id']):
            self.routing.require_protocol(self.connections.get(project["device_id"]))
        if name in {"open_workspace", "show_changes", "apply_patch", "edit"}:
            snapshot["_coding_owner"] = "grant:" + principal.grant_id if principal.grant_id else principal.actor
            snapshot["_coding_device"] = project["device_id"]
            snapshot["_coding_scopes"] = sorted(project_scopes(self.store, principal, project['id']))
        if name in COMPUTER_TOOLS:
            snapshot["_computer_owner"] = "grant:" + principal.grant_id if principal.grant_id else principal.actor
            snapshot["_computer_admin"] = principal.admin
        fingerprint = digest(json.dumps({"tool": name, "args": args, "project": snapshot, "device": project["device_id"]}, sort_keys=True, ensure_ascii=False))
        resources = [{'type': 'project', 'id': project['id']}] if project.get('id') else []
        if name in {'exec', 'vps_artifact_stage', 'vps_tmux_probe'} and args.get('target', '').startswith('vps:'):
            resources.append({'type': 'vps', 'id': args['target'][4:]})
        with self.store.lock:
            old = self.store.one("SELECT * FROM operations WHERE space_id IS ? AND actor=? AND idem=?", (principal.space_id, principal.actor, idem)) if idem else None
            if name == "tasks_list" and not idem:
                # Reuse only an outstanding metadata query from this exact grant.
                # Explicit keys retain their own receipts; completed results are
                # never cached and file reads retain their submission ordering.
                old = self.store.one("""SELECT * FROM operations WHERE actor=? AND grant_id IS ?
                    AND device_id=? AND project_id=? AND tool='tasks_list' AND fingerprint=?
                    AND idem IS NULL AND state IN ('queued','running') AND result IS NULL
                    AND payload IS NOT NULL AND cancel_requested=0 AND deadline>?
                    ORDER BY created LIMIT 1""",
                    (principal.actor, principal.grant_id, project["device_id"], project["id"], fingerprint, time.time()))
            if old:
                # Replay is not an exception to current visibility, even when
                # a caller already knows its own formerly permitted request key.
                self.operation_row(old['id'], principal, status_only=True)
                if old["fingerprint"] != fingerprint:
                    raise DevError("IDEMPOTENCY_CONFLICT", "幂等键已经用于不同请求；未执行新操作", 409, operation_id=old["id"])
                id = old["id"]
                if old["result"]:
                    self.conversations.admitted(principal, id, resources)
                    return id, json.loads(old["result"])
                # A retry wakes the durable worker; it does not allocate another operation.
                self.store.execute("UPDATE operations SET next_attempt=0 WHERE id=?", (id,))
            else:
                if self.online(project['device_id']):
                    require_compatible(getattr(self.connections.get(project['device_id']), 'tool_protocol', None), name)
                if name in TOOLS:
                    self.integrations.guard(name, args, project, principal)
                if name in (COMPUTER_TOOLS - {"computer_session_close"}) | {"browser_open", "browser_snapshot", "browser_action"} and not self.online(project["device_id"]):
                    raise DevError("COMPUTER_OFFLINE", "设备不在线，不排队保存延迟桌面操作；恢复后重新观察", 409, admitted=False)
                if name in DEVICE_ACTIONS | {SETTINGS_TOOL} and not self.online(project["device_id"]):
                    raise DevError("DEVICE_OFFLINE", "设备当前离线；设置操作未排队" if name == SETTINGS_TOOL else "设备当前离线；生命周期操作未排队", 409)
                device = self.store.one("SELECT enabled FROM devices WHERE id=?", (project["device_id"],))
                if not device or not device["enabled"]:
                    raise DevError("DEVICE_DISABLED", "设备已停用；请先在面板启用", 409)
                active = self.store.one("SELECT count(*) AS n FROM operations WHERE device_id=? AND state IN ('queued','running','reconnecting','cancelling')", (project["device_id"],))["n"]
                if name in DEVICE_ACTIONS and active:
                    raise DevError("DEVICE_BUSY", "该设备还有操作未完成；为避免更新或卸载中断任务，请先等待现有操作结束", 409)
                if active >= 64 and name != 'integration_control':
                    raise DevError("DEVICE_BUSY", "该设备已有 64 个待完成操作，请先查询并等待已有操作", 429, retryable=True, retry_after_seconds=3)
                id, now = uuid.uuid4().hex, time.time()
                self.integrations.prepare(id, name, args, project, principal)
                request = {"tool": name, "args": args, "project": snapshot, "tool_contract_version": wire_version(name),
                           "principal_context": {"user_id": principal.user_id, "space_id": principal.space_id,
                           "user_epoch": principal.user_epoch, "identity_id": principal.identity_id}}
                if project.get('_vps_context'):
                    request['vps_ref'] = project['_vps_context']
                payload = self.store.encrypt(json.dumps(request, ensure_ascii=False))
                lifecycle_ttl = 900 if name == "agent_update" else 120
                deadline_seconds = (min(self.queue_seconds, 15) if name in {"computer_action", "browser_action"} else
                                    min(self.queue_seconds, 60) if name in COMPUTER_TOOLS | {"browser_open", "browser_snapshot"} else
                                    min(self.queue_seconds, lifecycle_ttl) if name in DEVICE_ACTIONS else self.queue_seconds)
                # The source/route identity must become durable with the call.
                # A crash between INSERT and a later UPDATE must never create a
                # replayable routed operation without its shared-source hold.
                route_context = json.dumps(project["_route_context"], sort_keys=True) if project.get("_route_context") else None
                self.store.execute("INSERT INTO operations(id,device_id,project_id,actor,grant_id,tool,args_summary,fingerprint,idem,state,created,updated,payload,deadline,space_id,owner_user_id,route_context,authorization_context) VALUES (?,?,?,?,?,?,?,?,?,'queued',?,?,?,?,?,?,?,?)",
                    (id, project["device_id"], project.get("id"), principal.actor, principal.grant_id, name,
                     json.dumps(operation_summary(args), ensure_ascii=False), fingerprint, idem, now, now, payload, now + deadline_seconds, principal.space_id, principal.user_id, route_context, json.dumps(snapshot,sort_keys=True)))
                if name=='session':
                    self.execution_sessions.admitted(id,args,project,principal)
                self.store.audit(principal.actor, name, project.get("alias", ""), "queued", {"operation_id": id, "args": operation_summary(args)})
                self.diagnostics.record(id, "hub_received")
                self.publish("operation", {"id": id, "state": "queued", "tool": name})
        self.conversations.admitted(principal, id, resources)
        return id, None

    def authorized_result(self, identifier, result, principal):
        """A stored result is not authority to disclose it after a policy change."""
        try:
            op = self.operation_row(identifier, principal, status_only=True)
        except DevError as exc:
            # Keep the original receipt so a lost permission is not mistaken for
            # a failed execution and replayed with a fresh idempotency key.
            raise DevError(exc.code, exc.message, exc.status, operation_id=identifier) from exc
        unwrapped = self.unwrap(identifier, result)
        if op.get("tool") == "open_workspace" and op.get("project_id") and isinstance(unwrapped, dict):
            scoped = principal if principal.space_id else replace(principal, space_id=op["space_id"])
            linked = self.project_linked_vps(op["project_id"], scoped)
            unwrapped["project_vps"] = linked
            if isinstance(unwrapped.get("context"), dict) and isinstance(unwrapped["context"].get("execution"), dict):
                unwrapped["context"]["execution"]["project_vps"] = linked
        return unwrapped

    def expire_waiter(self, id, future):
        if self.futures.get(id) is future:
            self.futures.pop(id, None)

    @staticmethod
    def unwrap(id, result):
        if not result.get("ok"):
            error = result.get("error") or {}
            details = safe_detail(error)
            if error.get('next') == 'computer_observe':
                details['next'] = 'computer_observe'
            if error.get('input_sent') is False:
                details['input_sent'] = False
            raise DevError(error.get("code", "REMOTE_ERROR"), error.get("message", "远端操作失败") + f" [operation_id={id}]", 409, operation_id=id, retryable=False, **details)
        scrub_expired(result)
        return {"operation_id": id, **(result.get("data") or {})}

    def operation_principal(self, op, request=None):
        if op.get('grant_id'):
            return self.grant_principal(op['grant_id'])
        context = (request or {}).get('principal_context') or {}
        owner = op.get('owner_user_id')
        if not owner:
            raise DevError('ACCOUNT_DISABLED', '原操作缺少可信用户归属', 401)
        principal = Principal(op['actor'], owner, {'read'}, [], space_id=op.get('space_id'),
                              user_epoch=context.get('user_epoch'), identity_id=context.get('identity_id'))
        return iam.live_principal(self.store, principal)

    def permission_error(self,op,*,principal=None,status_only=False,defer_identity=False):
        if not op.get('payload') and not status_only:
            return 'The durable request is unavailable; its outcome must be inspected without replay'
        try:
            request=json.loads(self.store.decrypt(op['payload'])) if op.get('payload') else None
            snapshot=request['project'] if request else json.loads(op.get('authorization_context') or '{}')
            if op['grant_id']:
                caller=self.grant_principal(op['grant_id'])
            elif principal:
                caller=refresh_profile_principal(self.store,principal)
            else:
                context=(request or {}).get('principal_context',{})
                if not context:
                    context={'user_id':op['owner_user_id'],'space_id':op['space_id']}
                if context.get('space_id')!=op['space_id'] or context.get('user_id')!=op['owner_user_id']:
                    return 'The durable account/workspace identity does not match its operation'
                caller=iam.live_principal(self.store,Principal(op['actor'],context['user_id'],{'read'},[],
                    space_id=context['space_id'],user_epoch=context.get('user_epoch'),identity_id=context.get('identity_id')))
            if op['tool'] == SETTINGS_TOOL:
                require_settings_access(self, caller, op['device_id'])
            elif op['tool'] in DEVICE_ACTIONS:
                iam.require_device(self.store,caller,op['device_id'],manage=True)
                require_external_device(self.store,op['device_id'])
            elif snapshot.get('_validation_context'):
                expected=self.workspace_resources.require_validation(caller,snapshot,op['tool'],observe=status_only)
                if expected!=op['device_id']:
                    return 'The original validation device does not match'
            elif snapshot.get('_source_context'):
                self.require_source_context(caller,snapshot,op['tool'])
            elif snapshot.get('_session_context'):
                # The stored open envelope is completed before the Session is used.
                # Later calls retain the entire original selected device envelope.
                with_device={**snapshot,'device_id':op['device_id'],'space_id':op['space_id']}
                self.execution_sessions.validate(caller,with_device)
            elif snapshot.get('_vps_context'):
                self.vps.require(snapshot['_vps_context']['id'],caller,'execute')
                if op['project_id']:
                    require_access(self.store,caller,'read',project_id=op['project_id'])
            elif op['project_id']:
                require_access(self.store,caller,'read' if status_only else TOOLS[op['tool']].scope,project_id=op['project_id'])
            else:
                return 'The operation has no authorized resource context'
            if not status_only and request:
                denial=remote_codex_denial(op['tool'],request['args'],caller)
                if denial:
                    return denial
                if not snapshot.get('_session_context') or snapshot['_session_context'].get('opening'):
                    routed=self.routing.revalidate(op,request,caller)
                    if routed:
                        return routed
                if op['tool']=='routed_job_control':
                    selected={**snapshot,'device_id':op['device_id']}
                    self.routing.authorize_job_control(selected,request['args'],caller)
                self.integrations.before_delivery(op,request,caller)
                if request['project'].get('_integration_control'):
                    self.store.execute('UPDATE operations SET payload=? WHERE id=?',
                        (self.store.encrypt(json.dumps(request,ensure_ascii=False)),op['id']))
                if request['project'].get('_coding_owner'):
                    current=self.project(op['project_id'],caller)
                    request['project']['_coding_scopes']=sorted(project_scopes(self.store,caller,current['id']))
                    self.store.execute('UPDATE operations SET payload=? WHERE id=?',
                        (self.store.encrypt(json.dumps(request,ensure_ascii=False)),op['id']))
                if snapshot.get('_vps_context'):
                    return self.vps.permission_error(request,op['project_id'],caller)
            return None
        except DevError as exc:
            if defer_identity and exc.code in {'ENTITLEMENTS_STALE','ENTITLEMENTS_UNAVAILABLE'}:
                raise
            return exc.message
        except (ValueError,KeyError,TypeError):
            return 'The stored authorization context is invalid; no authority or replacement target was inferred'

    def _purge_computer(self):
        with self.store.lock, self.store.db:
            purge_database(self.store.db, "operations")

    async def delivery_loop(self):
        while not self.stopping:
            self.wake.clear()
            try:
                if time.monotonic() - self.computer_cleanup_at > 15:
                    await self.store.run(self._purge_computer)
                    self.computer_cleanup_at = time.monotonic()
                rows = await self.store.run(self.store.all, "SELECT id,device_id FROM operations WHERE state IN ('queued','running','reconnecting','cancelling') AND next_attempt<=? ORDER BY created LIMIT 128", (time.time(),))
                # Group per-device to retain submission order, without one dead link
                # delaying other home computers.
                devices = {}
                for row in rows:
                    devices.setdefault(row["device_id"], []).append(row["id"])
                await asyncio.gather(*(self.deliver_device(ids) for ids in devices.values()))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A transient full/locked database must not kill the only worker
                # merely because its error audit cannot be persisted either.
                with contextlib.suppress(Exception):
                    await self.store.run(self.store.audit, "hub", "delivery.error", status="error", detail={"type": type(exc).__name__})
            try:
                await asyncio.wait_for(self.wake.wait(), 1)
            except asyncio.TimeoutError:
                pass

    async def deliver_device(self, ids):
        for id in ids:
            if self.stopping:
                break
            try:
                # Each in-flight send holds a decrypted request. Bound that
                # memory even when many devices reconnect with large edits.
                async with self.delivery_slots:
                    await self.deliver(id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                with contextlib.suppress(Exception):
                    await self.store.run(self.store.execute, "UPDATE operations SET transport_error=?,next_attempt=? WHERE id=?", ("Delivery interrupted: " + type(exc).__name__, time.time() + self.retry_seconds, id))
                # Retain the request and operation ID even if the send outcome is unknown.

    async def deliver(self, id):
        async with self.dispatch_lock:
            prepared = await self.store.run(self._prepare_delivery, id)
        if prepared is None:
            return
        device_id, con, packets = prepared
        for packet in packets:
            authorized = await self.store.run(self.connection_authorized, device_id, con)
            if self.connections.get(device_id) is not con or con.unusable or not authorized:
                return
            await con.send(packet)

    def _prepare_delivery(self, id):
        packets = []
        with self.store.lock:
            op = self.store.one("SELECT * FROM operations WHERE id=?", (id,))
            if not op or op["state"] not in ACTIVE:
                return
            now = time.time()
            if not op["payload"]:
                return
            try:
                request = json.loads(self.store.decrypt(op["payload"]))
                if (not isinstance(request, dict) or request.get("tool") != op["tool"] or
                        not isinstance(request.get("args"), dict) or
                        not isinstance(request.get("project"), dict) or
                        not isinstance(request["project"].get("root"), str) or
                        op["tool"] not in TOOLS and op["tool"] not in {"system_validate", SETTINGS_TOOL} and op["tool"] not in DEVICE_ACTIONS):
                    raise ValueError("Invalid durable request")
            except Exception:
                self.complete(op, {"ok": False, "error": {"code": "RECOVERY_DATA_INVALID", "message": "持久请求无法解密，请检查 Hub 数据库与 master.key 是否配套"}})
                return
            identity_pending = False
            try:
                denied = self.permission_error(op, defer_identity=True)
            except DevError as exc:
                # A missing fresh snapshot is not a revocation. Preserve the
                # original operation and payload, but never dispatch without a
                # successful live authorization check. Queue deadlines remain.
                if exc.code not in {'ENTITLEMENTS_STALE', 'ENTITLEMENTS_UNAVAILABLE'}:
                    raise
                identity_pending, denied = True, exc.message
                self.store.execute('UPDATE operations SET transport_error=? WHERE id=?',
                                   (exc.code + ': ' + exc.message, id))
            if not denied and not op["cancel_requested"]:
                blocker = self.routing.source_blocker(op)
                if blocker:
                    self.store.execute("UPDATE operations SET transport_error=?,next_attempt=? WHERE id=?", ("Waiting for another operation on this shared source", now + 1, id))
                    return
            # Never trust a client-supplied origin, UA or project field. Durable
            # actor/grant columns originate from Auth, not tool arguments.
            panel = not op['grant_id'] and op['actor'].startswith(('panel:', 'admin_mcp:'))
            grant = self.store.one('SELECT * FROM grants WHERE id=?', (op['grant_id'],)) if op['grant_id'] else None
            try:
                delivery_principal = self.operation_principal(op, request)
                delivery_scopes = sorted(project_scopes(self.store, delivery_principal, op['project_id'])) if op['project_id'] else []
                delivery_admin = delivery_principal.admin
            except DevError:
                delivery_scopes, delivery_admin = [], False
                delivery_principal = Principal(op["actor"], "", set(), [], grant_id=op["grant_id"])
            if '_coding_scopes' in request['project']:
                request['project']['_coding_scopes'] = delivery_scopes
            request['integration_context'] = {'owner': 'grant:'+op['grant_id'] if op['grant_id'] else op['actor'],
                'admin': delivery_admin, 'device_id': op['device_id'], 'scopes': delivery_scopes}
            if not op['accepted_at'] and op['project_id'] and op['tool'] in TOOLS:
                current_project = self.store.one('SELECT * FROM projects WHERE id=?', (op['project_id'],))
                if current_project:
                    try:self.integrations.guard(op['tool'], request['args'], {**current_project, **request['project'], 'device_id': op['device_id']}, delivery_principal)
                    except DevError as exc:denied = denied or exc.message
            request["execution_policy"] = {"version": POLICY_VERSION,
                "origin": "panel" if panel else "mcp",
                "block_local_codex": not panel and hub_blocks_codex()}
            policy_denied = None
            if not op["accepted_at"]:
                policy_code = "CODEX_REMOTE_DISABLED"
                try:
                    policy_denied = remote_codex_denial(op["tool"], request["args"],
                        Principal(op["actor"], "", set(), [], grant_id=op["grant_id"], admin=panel))
                except DevError as exc:
                    # Missing grammar/analysis limits are terminal for unsent work,
                    # not a transport fault that should remain queued forever.
                    policy_code, policy_denied = exc.code, exc.message
                if policy_denied and not op["attempts"]:
                    self.complete(op, {"ok": False, "error": {"code": policy_code, "message": policy_denied}})
                    return
                denied = denied or policy_denied
            # Already accepted/ambiguous work is probed, never silently replayed or killed.
            expired = bool(op["deadline"] and now > op["deadline"])
            if identity_pending and not op['attempts']:
                if not expired and not op['cancel_requested']:
                    self.store.execute('UPDATE operations SET next_attempt=? WHERE id=?', (now + 10, id))
                    return
                denied = None  # Respect explicit cancellation and queue expiry.
            elif not identity_pending and not denied and str(op.get('transport_error') or '').startswith('ENTITLEMENTS_'):
                self.store.execute('UPDATE operations SET transport_error=NULL WHERE id=?', (id,))
            if not op["attempts"] and (expired or denied or op["cancel_requested"]):
                code = "AUTHORIZATION_CHANGED" if denied else "CANCELLED" if op["cancel_requested"] else "QUEUE_EXPIRED"
                self.complete(op, {"ok": False, "error": {"code": code, "message": denied or "排队操作已取消或超过首次执行期限；没有执行"}})
                return
            con = self.connections.get(op["device_id"])
            if not con or not self.online(op["device_id"]):
                self.store.execute("UPDATE operations SET next_attempt=? WHERE id=?", (now + self.retry_seconds, id))
                return
            try:
                if request['project'].get('_source_boundary'):
                    self.routing.require_protocol(con)
                validate_call_epoch(op['tool'], request.get('tool_contract_version'))
                require_compatible(getattr(con, 'tool_protocol', None), op['tool'])
            except DevError as exc:
                if not op['attempts']:
                    self.complete(op, {'ok': False, 'error': {'code': exc.code, 'message': exc.message}})
                    return
                # An older send may have executed: recover its receipt, not a
                # newly interpreted call under changed tool semantics.
                denied = denied or exc.message
            if op.get("journal_id") and op["journal_id"] != con.journal_id:
                self.complete(op, {"ok": False, "error": {"code": "JOURNAL_CHANGED", "message": "Agent 操作账本已变化，不能证明旧操作是否执行；停止重放，请检查本机结果"}})
                return
            self.store.execute("UPDATE operations SET next_attempt=? WHERE id=?", (now + (15 if op["accepted_at"] else self.retry_seconds), id))
            # Commit the send decision without holding the global admission lock
            # across network I/O. Another device/HTTP caller must not wait for a
            # half-open home connection. A concurrent cancel is durable and follows
            # the same operation; it cannot be mistaken for an unsent cancellation.
            if op["cancel_requested"]:
                packets.append({"type": "cancel", "id": id})
            elif denied and not identity_pending and op["attempts"] and getattr(con, 'cancel_pending_protocol', 0) == 1:
                # A capability-gated conditional fence is safe even if the
                # accepted/started ACK was lost. The Agent ignores it once
                # running; never turn revocation into an unconditional kill.
                packets.append({"type": "cancel_pending", "id": id})
            if op["accepted_at"] or expired or denied or op["cancel_requested"] and op["attempts"]:
                packets.append({"type": "probe", "id": id})
            else:
                if "vps_ref" in request:
                    try:
                        request = self.vps.transport(request, op["project_id"])
                    except DevError as exc:
                        if op["attempts"]:
                            # An earlier send may already have executed. Recover
                            # that journal result instead of claiming no execution.
                            packets.append({"type": "probe", "id": id})
                        else:
                            self.complete(op, {"ok": False, "error": {"code": exc.code, "message": exc.message}})
                        request = None
                if request is not None:
                    self.store.execute("UPDATE operations SET attempts=attempts+1,journal_id=COALESCE(journal_id,?),updated=? WHERE id=?", (con.journal_id, now, id))
                    self.diagnostics.record(id, "dispatched")
                    packets.append({"type": "call", "id": id, **request, "not_after": op["deadline"], "tool_contract_version": request.get("tool_contract_version", 1)})
        return op["device_id"], con, packets

    def complete(self, op, result):
        # Callers may hold an old row while a newer result/output was committed.
        op = self.store.one("SELECT * FROM operations WHERE id=?", (op["id"],))
        if not op:
            return
        if op["state"] in {"succeeded", "failed", "cancelled"}:
            return
        if (not isinstance(result, dict) or type(result.get("ok")) is not bool or
                result.get("data") is not None and not isinstance(result["data"], dict) or
                result.get("error") is not None and not isinstance(result["error"], dict) or
                isinstance(result.get("error"), dict) and any(
                    k in result["error"] and not isinstance(result["error"][k], str) for k in ("code", "message"))):
            result = {"ok": False, "error": {"code": "INVALID_AGENT_RESULT", "message": "Agent 返回的结果格式无效，请检查本机执行结果"}}
        rch_test = False
        if result["ok"]:
            data = result.get("data") or {}
            # Re-evaluate older Runner receipts. Job controls have their own
            # exit status, independent of the test they observe or recover.
            if op['tool'] == 'routed_exec':
                plan = json.loads(op.get('authorization_context') or '{}').get('_execution_plan', {})
                rch_test = plan.get('provider') == 'rch' or data.get('provider') == 'rch'
            if rch_test:
                result = {**result, 'data': {**data, **rch_test_status(data)}}
            elif 'exit_code' in data:
                ok = type(data["exit_code"]) is int and data["exit_code"] == 0 and not data.get("timed_out") and not data.get("cancelled") and not data.get("remote_execution_uncertain")
                result = {**result, "data": {**data, "command_ok": ok}}
        from hub.runner_settings import remember as remember_settings
        remember_settings(self, op, result)
        self.integrations.complete(op, result)
        self.execution_sessions.completed(op,result)
        if op.get('route_context') and result.get('ok'):
            result = {**result, 'data': {**(result.get('data') or {}), 'route': json.loads(op['route_context'])}}
        if op["tool"] == "artifacts_register" and result["ok"]:
            try:self.artifacts.register_result(op,result.get("data") or {})
            except DevError as exc:
                result={"ok":False,"error":{"code":exc.code,"message":exc.message}}
        self.diagnostics.ingest(op["id"], result.get("trace"))
        encoded = json.dumps(result, ensure_ascii=False)
        if op["result"] == encoded:
            return
        data = result.get("data") or {}
        error = result.get("error") or {}
        state = "succeeded" if result["ok"] else "failed"
        if error.get("code") in {"INTERRUPTED", "JOURNAL_CHANGED", "RECOVERY_DATA_INVALID", "INVALID_AGENT_RESULT", "DURABILITY_UNCONFIRMED", "CONFIG_WRITE_UNCERTAIN", "COMPUTER_ACTION_UNCERTAIN", "BROWSER_ACTION_UNCERTAIN"}:
            state = "needs_review"
        elif error.get("code") == "CANCELLED" or data.get("cancelled"):
            state = "cancelled"
        elif op["tool"] in {"routed_exec", "routed_job_control", "tasks_run", "shell_exec", "ssh_exec", "vps_exec", "exec", "validation_run", "git_status", "git_diff", "git_log"} and result["ok"]:
            if not data.get("command_ok", False):
                state = "failed"
                if rch_test and data.get('rch_outcome') == 'failed':
                    error = {'message': f"RCH 客户端退出码 {data.get('exit_code')}，远程测试退出码 {data['rch'].get('exit_code')}，请查看任务输出"}
                elif data.get('provider') == 'rch':
                    error = {'message': f"RCH 退出码 {data.get('exit_code')}，请查看远程任务输出"}
                else:
                    error = {"message": "本机任务执行超时" if data.get("timed_out") else f"本机任务退出码 {data.get('exit_code')}；请查看操作输出"}
        if op['tool'] in COMPUTER_TOOLS and data.get('native_is_error'):
            state = 'needs_review' if data.get('action_outcome') == 'uncertain' else 'failed'
            error = {'message': '原生桌面工具报错；检查本机权限与界面，勿盲目重放输入'}
        if op['tool'] in {'apply_patch', 'edit'} and data.get('success') is False:
            state = 'needs_review' if data.get('outcome') == 'partial' else 'failed'
            error = data.get('error') or {'message': '批量补丁未完成，请核查备份与回滚结果'}
        if data.get("remote_execution_uncertain") or error.get("code") in {"RCH_ALREADY_SUBMITTED", "RCH_JOB_IDENTITY_CHANGED", "RCH_EXECUTION_UNCERTAIN"}:
            state = "needs_review"
            error = {"message": "Remote execution outcome is unconfirmed; observe the original operation or session, never replay it"}
            if data.get('rch_outcome') == 'source_unshared':
                error = {'message': 'RCH cannot share this working directory with the selected worker. Check the shared workspace mapping and inspect the original operation.'}
            elif data.get('rch_outcome') == 'worker_unavailable':
                error = {'message': 'No eligible RCH worker available. Inspect the original operation. Local fallback is disabled.'}
            elif data.get('rch_outcome') == 'insufficient_capacity':
                error = {'message': 'RCH has insufficient free worker slots. Inspect the original operation. Local fallback is disabled.'}
        self.routing.complete_control(op, data)
        raw_out = data.get("output") if "output" in data else None
        final_out, seq_bump = self.operation_output.prepare_terminal(op, raw_out)
        with self.store.transaction():
            changed = self.store.db.execute(
                "UPDATE operations SET state=?,result=?,error=?,output=?,terminal_output_chars=?,updated=?,output_seq=output_seq+?,payload=NULL,transport_error=NULL WHERE id=? AND state NOT IN ('succeeded','failed','cancelled')",
                (state, encoded, error.get("message"), final_out, len(final_out), time.time(), seq_bump, op["id"]),
            )
            if not changed.rowcount:
                return
            self.operation_output.cleanup_tail(op["id"])
        # Notify after commit, even if auxiliary auditing subsequently fails.
        self.notify_operation(op["id"])
        self.store.audit(op["actor"], op["tool"], op["id"], state,
            {"operation_id": op["id"], "duration_ms": round((time.time() - op["created"]) * 1000),
             "error": error.get("message"), "path": data.get("path"), "backup_id": data.get("backup_id"), "exit_code": data.get("exit_code")}, target_kind="operation")
        self.diagnostics.record(op["id"], "hub_completed")
        self.publish("operation", {"id": op["id"], "state": state, "tool": op["tool"]})
        self.store.after_commit(lambda: self.on_loop(self._resolve_result, op["id"], result))

    def _resolve_result(self, identifier, result):
        future = self.futures.pop(identifier, None)
        if future and not future.done():
            self._signal_owner(future, self._set_result, future, result)

    @staticmethod
    def _set_result(future, result):
        if not future.done():
            future.set_result(result)

    def _receive_operation_event(self, device_id, connection, data):
        if self.connections.get(device_id) is not connection or not self.connection_authorized(device_id, connection):
            return None
        kind, id = data.get("type"), data.get("id")
        op = self.store.one("SELECT * FROM operations WHERE id=? AND device_id=?", (id, device_id))
        if not op:
            if kind == "result" and isinstance(id, str):
                return {"type": "ack", "id": id}
            return None
        if op["journal_id"] and op["journal_id"] != connection.journal_id:
            # Outbox replay races with the delivery worker after hello.
            # Apply the same epoch fence to inbound events as to calls.
            self.complete(op, {"ok": False, "error": {"code": "JOURNAL_CHANGED", "message": "Agent 操作账本已变化，不能证明旧操作结果；请检查本机"}})
            if kind == "result":
                return {"type": "ack", "id": id}
            return None
        if kind == "trace":
            self.diagnostics.ingest(id, data.get("trace"))
            self.publish("trace", {"id": id})
            return None
        if kind in {"accepted", "started"} and op["state"] in ACTIVE:
            state = "cancelling" if op["cancel_requested"] else "running" if kind == "started" else "queued"
            self.store.execute("UPDATE operations SET accepted_at=COALESCE(accepted_at,?),state=?,transport_error=NULL,updated=? WHERE id=?", (time.time(), state, time.time(), id))
            self.publish("operation", {"id": id, "state": state})
        elif kind == "status" and op["state"] in ACTIVE:
            if data.get("status") in {"running", "accepted"}:
                state = "cancelling" if op["cancel_requested"] else "running" if data["status"] == "running" else "queued"
                self.store.execute("UPDATE operations SET accepted_at=COALESCE(accepted_at,?),state=?,transport_error=NULL WHERE id=?", (time.time(), state, id))
            elif data.get("status") in {"missing", "retryable"}:
                # retryable is issued only for a read or a command that had
                # not started before an Agent restart. Never rerun side effects.
                if data["status"] == "missing" and op["accepted_at"]:
                    self.complete(op, {"ok": False, "error": {"code": "JOURNAL_CHANGED", "message": "Agent 找不到已确认接收的操作记录；请检查本机，不自动重跑"}})
                elif op["cancel_requested"] or op["deadline"] and time.time() > op["deadline"]:
                    self.complete(op, {"ok": False, "error": {"code": "CANCELLED" if op["cancel_requested"] else "QUEUE_EXPIRED", "message": "Agent 确认没有开始执行，该排队操作已取消或过期"}})
                else:
                    # Revalidate current permissions in deliver() before replay.
                    self.store.execute("UPDATE operations SET accepted_at=NULL,next_attempt=0,state='queued',attempts=0 WHERE id=?", (id,))
                    self.wake_delivery()
        elif kind == "output" and op["tool"] in PROCESS_TOOLS and op["state"] in ACTIVE | {"unknown", "needs_review"}:
            written_seq = self.operation_output.write_live(
                op,
                text=str(data.get("text", "")),
                snapshot=bool(data.get("snapshot")),
                seq=data.get("seq"),
            )
            if written_seq is None:
                return None
            self.publish("output", {"id": id})
        elif kind == "result":
            result = data.get("result")
            self.complete(op, result)
            return {"type": "ack", "id": id}

    def _heartbeat(self, device_id, connection, info, data):
        if self.connections.get(device_id) is not connection or not self.connection_authorized(device_id, connection):
            return
        changed = False
        build = data.get("build")
        if isinstance(build, dict) and len(json.dumps(build)) <= 12000:
            info["build"] = build
            changed = True
        actions = data.get("device_actions")
        if isinstance(actions, list) and len(actions) <= 16 and all(isinstance(x, str) and len(x) <= 100 for x in actions):
            info["device_actions"] = sorted(set(actions) & DEVICE_ACTIONS)
            changed = True
        management = public_management(data.get("management"))
        if management != info.get("management"):
            info["management"] = management
            changed = True
        if changed:
            self.store.execute("UPDATE devices SET info=? WHERE id=?", (json.dumps(info, ensure_ascii=False), device_id))
        return None


    def _touch_agent(self, device_id, connection):
        if self.connections.get(device_id) is not connection or not self.connection_authorized(device_id, connection):
            return False
        connection.last_seen = time.time()
        self.store.execute("UPDATE devices SET last_seen=? WHERE id=?", (connection.last_seen, device_id))
        return True

    def _register_agent(self, device_id, connection, info, device):
        if not self._touch_agent(device_id, connection):
            return False
        with self.store.lock, self.store.db:
            self.store.execute("UPDATE devices SET info=?,last_seen=? WHERE id=?", (json.dumps(info, ensure_ascii=False), time.time(), device_id))
            self.store.execute("UPDATE operations SET next_attempt=0 WHERE device_id=? AND state IN ('queued','running','reconnecting','cancelling')", (device_id,))
            from hub.vps_inventory import observe
            observe(self, device_id, getattr(connection, "ssh_inventory", None))
            self.store.audit("device:" + device["name"], "device.connected", device_id)
            self.publish("device", {"id": device_id, "online": True})
            self.wake_delivery()
        return True

    async def agent_socket(self, websocket: WebSocket, device_id: str):
        device = await self.store.run(self.store.one, "SELECT * FROM devices WHERE id=?", (device_id,))
        if not device or not device["enabled"] or await self.store.run(is_builtin_device, self.store, device_id):
            await websocket.close(code=4404)
            return
        await websocket.accept()
        await self.agent_session(websocket, device_id)

    async def agent_session(self, transport, device_id: str, *, local_revision=None):
        device = await self.store.run(self.store.one, "SELECT * FROM devices WHERE id=?", (device_id,))
        builtin = await self.store.run(is_builtin_device, self.store, device_id)
        if (not device or not device["enabled"] or
                (builtin and type(local_revision) is not int) or
                (not builtin and local_revision is not None)):
            await transport.close(code=4404)
            return
        challenge = token(32)
        connection = None
        authenticated = False
        try:
            await asyncio.wait_for(transport.send_json({"type": "challenge", "challenge": challenge}), 4)
            channel = SecureChannel(self.store.decrypt(device["secret"]), challenge, device_id, "hub")
            connection = Connection(transport, channel)
            connection.device_secret = device["secret"]
            connection.local_revision = local_revision
            hello = channel.unpack(await asyncio.wait_for(transport.receive_text(), 10))
            if hello.get("type") != "hello":
                raise ValueError("Invalid hello")
            connection.tool_protocol = negotiate(hello)
            connection.project_routing_protocol = 1 if hello.get('project_routing_protocol') == 1 else 0
            connection.workspace_protocol = 1 if type(hello.get('workspace_protocol')) is int and hello['workspace_protocol']==1 else 0
            connection.journal_id = hello.get("journal_id")
            connection.protocol = hello.get("delivery_protocol", 1)
            connection.cancel_pending_protocol = 1 if type(hello.get("cancel_pending_protocol")) is int and hello["cancel_pending_protocol"] == 1 else 0
            connection.native_protocol = 1 if hello.get("native_protocol") == 1 else 0
            connection.native_chat_protocol = hello.get("native_chat_protocol") if type(hello.get("native_chat_protocol")) is int and hello["native_chat_protocol"] in (1, 2, 3) else 0
            if (type(connection.protocol) is not int or connection.protocol != 2 or
                    not isinstance(connection.journal_id, str) or not 1 <= len(connection.journal_id) <= 128):
                raise ValueError("Agent must support durable delivery protocol 2 with a journal ID")
            if self.stopping or not await self.store.run(self.connection_authorized, device_id, connection):
                return
            authenticated = True
            info = {k: safe_summary(hello[k], 1024) for k in ("name", "version", "platform", "hostname", "python", "roots", "journal_id", "delivery_protocol") if k in hello}
            capabilities = hello.get("capabilities")
            if isinstance(capabilities, list) and len(capabilities) <= 256 and all(isinstance(x, str) and len(x) <= 100 for x in capabilities):
                info["capabilities"] = capabilities
            actions = hello.get("device_actions")
            if isinstance(actions, list) and len(actions) <= 16 and all(isinstance(x, str) and len(x) <= 100 for x in actions):
                info["device_actions"] = sorted(set(actions) & DEVICE_ACTIONS)
            info["management"] = public_management(hello.get("management"))
            info["shell_enabled"] = hello.get("shell_enabled") is True
            if hello.get('rch_status') in ('disabled', 'missing', 'incompatible', 'ready'):
                info['rch_status'] = hello['rch_status']
            if hello.get('rch_workspace') in ('default', 'shared'):
                info['rch_workspace'] = hello['rch_workspace']
            info["ssh_enabled"] = hello.get("ssh_enabled") is True
            info["workspace_protocol"] = connection.workspace_protocol
            info["execution_sessions"] = hello.get("execution_sessions", {})
            info["cancel_pending_protocol"] = connection.cancel_pending_protocol
            connection.native_security_protocol = 1 if hello.get("native_security_protocol") == 1 else 0
            info["native_security_protocol"] = connection.native_security_protocol
            info["native_protocol"] = connection.native_protocol
            info["native_chat_protocol"] = connection.native_chat_protocol
            info["tool_protocol"] = connection.tool_protocol.public(catalog_digest())
            connection.ssh_inventory = hello.get("ssh_inventory")
            if connection.ssh_inventory is not None:
                from hub.vps_inventory import validate_inventory
                validate_inventory(connection.ssh_inventory)
            info["ssh_inventory_revision"] = (connection.ssh_inventory or {}).get("configuration_revision")
            info["ssh_inventory_seen_at"] = time.time()
            build = hello.get("build")
            if isinstance(build, dict) and len(json.dumps(build)) <= 12000:
                info["build"] = build
            # Complete the handshake before making this connection available for calls.
            await connection.send({"type": "ready", "heartbeat_seconds": 12, "delivery_protocol": 2, **advertisement(catalog_digest())})
            if self.stopping or not await self.store.run(self.connection_authorized, device_id, connection):
                return
            old = self.connections.get(device_id)
            connection.last_seen = time.time()
            self.connections[device_id] = connection
            if old:
                old.unusable = True
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(old.socket.close(code=4001, reason="Replaced by new authenticated connection"), 2)
            if self.connections.get(device_id) is not connection or not await self.store.run(self.connection_authorized, device_id, connection):
                return
            if not await self.store.run(self._register_agent, device_id, connection, info, device):
                return
            while not self.stopping:
                packet = await asyncio.wait_for(transport.receive_text(), 45)
                data = channel.unpack(packet)
                if not await self.store.run(self._touch_agent, device_id, connection):
                    break  # Fence a replaced socket before accepting its late events.
                kind, id = data.get("type"), data.get("id")
                if kind == "heartbeat":
                    await self.store.run(self._heartbeat, device_id, connection, info, data)
                    continue
                if kind in {"computer_approval", "computer_approval_closed"}:
                    await self.store.run(self.computer_approvals.receive,device_id,connection,data)
                    continue
                if kind in {"native_reply", "native_sync"}:
                    await self.native.receive(device_id, connection, data)
                    continue
                if kind == "artifact_chunk":
                    self.artifacts.receive(connection,data)
                    continue
                acknowledgement = await self.store.run(self._receive_operation_event, device_id, connection, data)
                if acknowledgement is not None:
                    await connection.send(acknowledgement)

        except (WebSocketDisconnect, ConnectionError, asyncio.TimeoutError):
            pass
        except Exception as exc:
            with contextlib.suppress(Exception):
                await self.store.run(self.store.audit, "device:" + device["name"], "device.protocol_error", device_id, "error", {"type": type(exc).__name__}, target_kind="device")
        finally:
            if connection is not None and await self.detach(device_id, connection):
                if authenticated:
                    with contextlib.suppress(Exception):
                        await self.store.run(self.store.audit, "device:" + device["name"], "device.disconnected", device_id, "offline", target_kind="device")
            with contextlib.suppress(Exception):
                await asyncio.wait_for(transport.close(), 2)

    async def stop(self):
        self.stopping = True
        for id in self.operation_waiters:
            self.notify_operation(id)
        self.artifacts.close()
        self.wake_delivery()
        if self.worker:
            self.worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.worker
        async def close_connection(c):
            c.unusable = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(c.socket.close(code=1001), 2)
        await asyncio.gather(*(close_connection(c) for c in list(self.connections.values())))
        for future in self.futures.values():
            if not future.done():
                self._signal_owner(future, future.cancel)
        self.futures.clear()
