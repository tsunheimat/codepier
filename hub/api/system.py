from __future__ import annotations
import asyncio
from fastapi import APIRouter
from hub.db_worker import database_endpoint
from hub.api.context import HubContext
import sqlite3
from datetime import datetime
from fastapi import Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse
from shared.core_contracts import CORE_TOOLS
from shared.contracts import tool_definitions
from hub import iam
from shared.util import VERSION, DevError
from hub.api.models import ComputerDecision, ToolCall
from hub.api.devices import device_rows
from hub.api.activity import operation_rows, audit_rows, operation_filter



def make_system_router(context: HubContext):
    router = APIRouter()
    store, runtime, auth = context.store, context.runtime, context.auth
    config, maintenance = context.config, context.maintenance
    public_url, BASE = context.public_url, context.base

    probe = None

    def live() -> bool:
        return bool(not runtime.stopping and runtime.worker is not None and not runtime.worker.done())

    @router.get("/livez")
    async def liveness():
        ok = live()
        return JSONResponse({"status": "ok" if ok else "unavailable", "version": VERSION}, status_code=200 if ok else 503)

    async def _db_probe() -> bool:
        try:
            return bool(await store.run(store.one, "SELECT 1 AS ok"))
        except (sqlite3.Error, RuntimeError, DevError):
            return False

    @router.get("/readyz")
    async def readiness():
        nonlocal probe
        if maintenance.active() or not live():
            return JSONResponse({"status": "unavailable", "version": VERSION}, status_code=503)
        if probe is None or probe.done():
            probe = asyncio.create_task(_db_probe())
        done, _ = await asyncio.wait((probe,), timeout=0.75)
        ok = bool(done and next(iter(done)).result() and live() and not maintenance.active())
        return JSONResponse({"status": "ok" if ok else "unavailable", "version": VERSION}, status_code=200 if ok else 503)

    @router.get("/healthz")
    @database_endpoint(store)
    def health():
        try:
            ready = bool(not runtime.stopping and runtime.worker and not runtime.worker.done() and store.one("SELECT 1 AS ok"))
        except sqlite3.Error:
            ready = False
        if not ready:
            return JSONResponse({"status": "unavailable", "version": VERSION}, status_code=503)
        return {"status": "ok", "version": VERSION, "panel_update": maintenance.status(),
                "diagnostics": {"write_errors": runtime.diagnostics.errors,
                                "activity_write_errors": runtime.integrations.write_errors}}

    @router.get("/api/overview")
    @database_endpoint(store)
    def overview(request: Request):
        principal = auth.panel(request)
        tz = config.timezone
        today = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        devices = device_rows(store, runtime, principal)
        projects = runtime.list_projects(principal)
        clause, args = operation_filter(store, principal, '')
        clause = '('+clause+')'
        counts = {r['state']:r['n'] for r in store.all('SELECT state,count(*) AS n FROM operations WHERE '+clause+' AND created>=? GROUP BY state', (*args,today))}
        return {"devices": devices, "projects": projects, "online_devices": sum(1 for d in devices if d["online"]),
            "today_operations": sum(counts.values()), "today_succeeded": counts.get("succeeded", 0), "today_failed": counts.get("failed", 0),
            "active_operations": store.one("SELECT count(*) AS n FROM operations WHERE "+clause+" AND state IN ('running','queued','reconnecting','cancelling')",args)["n"],
            "recent_operations": operation_rows(store, principal, limit=8, runtime=runtime), "recent_audit": audit_rows(store, principal, limit=6),
            "mcp_url": public_url() + "/mcp", "version": VERSION, "tool_count": len(tool_definitions()), "native_core_tool_count": len(CORE_TOOLS), "timezone": str(tz)}

    @router.post("/api/tools/call")
    async def call_tool(request: Request, body: ToolCall):
        principal = await store.run(auth.panel, request, True)
        from hub.session_activity import current_activity, mark_error
        from hub.conversations import current_conversation
        trace = None
        context = current_activity.set(None)
        conversation_context = current_conversation.set(None)
        delivered = False
        try:
            try:
                trace = await store.run(runtime.session_activity.begin, principal, 'tools/call',
                                        {'name': body.tool, 'arguments': body.arguments}, {})
                if trace:
                    runtime.session_activity.start_context(trace)
            except Exception:
                runtime.session_activity.write_errors += 1
            value = await runtime.invoke(body.tool, body.arguments, principal)
            delivered = True
            if value.get('error') or value.get('ok') is False:
                mark_error('TOOL_ERROR')
            return value
        except DevError as exc:
            mark_error(exc.code)
            raise
        finally:
            try:
                await store.run(runtime.session_activity.finish, trace, delivered=delivered)
            finally:
                current_activity.reset(context)
                current_conversation.reset(conversation_context)

    @router.get("/api/computer/approvals")
    async def computer_approvals(request: Request):
        principal = await store.run(auth.panel, request)
        return {"approvals": await store.run(runtime.computer_approvals.list, principal)}

    @router.post("/api/computer/approvals/{identifier}")
    async def computer_decision(identifier: str, request: Request, body: ComputerDecision):
        principal = await store.run(auth.panel, request, True)
        return await runtime.computer_approvals.decide(identifier, body.action, principal)

    @router.websocket("/agent/ws/{device_id}")
    async def agent_ws(websocket: WebSocket, device_id: str):
        await runtime.agent_socket(websocket, device_id)

    @router.get("/")
    async def index():
        return FileResponse(BASE / "web" / "index.html", headers={"Cache-Control": "no-cache"})


    return router
