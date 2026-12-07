"""Workspace-bound Web SSH Terminal API layered over Runner-owned OpenSSH PTY & tmux sessions.

Strictly enforces CodePier v2.1 `space_vps` + Profile whole-VPS Shell (`execute`) grants
without storing or accepting any SSH passwords or raw host/port targets on the Hub.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import contextlib
import json
from typing import Literal
import uuid

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from pydantic import Field

from hub import iam
from hub.resource_context import in_resource
from shared.util import DevError
from shared.workspace_contracts import WorkspaceModel


class TerminalCheckInput(WorkspaceModel):
    timeout_seconds: int = Field(default=15, ge=2, le=60)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class TerminalOpenInput(WorkspaceModel):
    persistence: Literal["tmux", "none"] = "tmux"
    tmux_session_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")
    rows: int = Field(default=24, ge=1, le=1000)
    cols: int = Field(default=80, ge=1, le=2000)
    cwd: str = Field(default=".", min_length=1, max_length=4096)
    idempotency_key: str = Field(min_length=8, max_length=128)


class TerminalCloseInput(WorkspaceModel):
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class VPSTerminalService:
    def __init__(self, runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.active_sockets: set[WebSocket] = set()

    def active_count(self) -> int:
        return len(self.active_sockets)

    def maintenance_busy(self) -> bool:
        if tuple(self.active_sockets.copy()):
            return True
        return (
            self.store.one(
                "SELECT 1 AS busy FROM execution_sessions "
                "WHERE vps_id IS NOT NULL AND mode='pty' AND state IN ('opening','active') LIMIT 1"
            )
            is not None
        )

    async def _finish_if_pending(self, receipt: dict, principal, wait_seconds: int = 10) -> dict:
        op_id = receipt.get("operation_id") or receipt.get("id")
        latest = receipt
        if latest.get("pending") and op_id:
            deadline = asyncio.get_running_loop().time() + wait_seconds
            while True:
                latest = await self.store.run(
                    self.runtime.operation,
                    op_id,
                    principal,
                    {"include_output": True, "include_result": True, "output_limit": 8000},
                )
                if not latest.get("pending"):
                    break
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    return latest
                await self.runtime.wait_operation(op_id, principal, max(1, int(min(remaining, 2))))
        if isinstance(latest.get("result"), dict):
            result = latest["result"]
            if not result.get("ok"):
                err = result.get("error") or {}
                raise DevError(
                    err.get("code", "REMOTE_ERROR"),
                    err.get("message", "VPS 终端操作失败"),
                    409,
                    operation_id=op_id,
                )
            return {"operation_id": op_id, **(result.get("data") or {})}
        return latest


def make_vps_terminal_router(auth, runtime):
    router = APIRouter()
    store = runtime.store
    service = VPSTerminalService(runtime)
    runtime.vps_terminal = service

    def _space_principal(request: Request, space_id: str, csrf: bool = True):
        principal = auth.panel(request, csrf)
        if principal.space_id is not None and principal.space_id != space_id:
            raise DevError('RESOURCE_NOT_FOUND', 'Resource is not in this workspace', 404)
        return iam.live_principal(store, replace(principal, space_id=space_id))

    @router.post("/api/spaces/{space_id}/vps/{binding_id}/terminal/check")
    async def check_terminal(
        space_id: str,
        binding_id: str,
        request: Request,
        body: TerminalCheckInput | None = None,
    ):
        opts = body or TerminalCheckInput()
        principal = await store.run(_space_principal, request, space_id, True)
        await store.run(runtime.vps.require, binding_id, principal, "execute")
        receipt = await runtime.invoke(
            "vps_tmux_probe",
            {
                "target": f"vps:{binding_id}",
                "timeout_seconds": opts.timeout_seconds,
                **(
                    {"idempotency_key": opts.idempotency_key}
                    if opts.idempotency_key
                    else {}
                ),
            },
            principal,
        )
        completed = await service._finish_if_pending(receipt, principal, wait_seconds=10)
        return {"vps_id": binding_id, "target": f"vps:{binding_id}", "tmux": completed}

    @router.post("/api/spaces/{space_id}/vps/{binding_id}/terminal/sessions")
    async def open_terminal_session(
        space_id: str,
        binding_id: str,
        request: Request,
        body: TerminalOpenInput,
    ):
        principal = await store.run(_space_principal, request, space_id, True)
        await store.run(runtime.vps.require, binding_id, principal, "execute")
        receipt = await runtime.invoke(
            "session",
            {
                "operation": "open",
                "target": f"vps:{binding_id}",
                "mode": "pty",
                "persistence": body.persistence,
                "tmux_session_id": body.tmux_session_id,
                "rows": body.rows,
                "cols": body.cols,
                "cwd": body.cwd,
                "yield_seconds": 5,
                "idempotency_key": body.idempotency_key,
            },
            principal,
        )
        return await service._finish_if_pending(receipt, principal, wait_seconds=10)

    @router.post("/api/vps-terminal/sessions/{session_id}/close")
    async def close_terminal_session(
        session_id: str,
        request: Request,
        body: TerminalCloseInput | None = None,
    ):
        opts = body or TerminalCloseInput()
        panel = await store.run(auth.panel, request, True)
        principal = await store.run(in_resource, store, panel, "execution_sessions", session_id)
        idem = opts.idempotency_key or f"close-{session_id}-{uuid.uuid4().hex[:12]}"
        receipt = await runtime.invoke(
            "session",
            {
                "operation": "close",
                "session_id": session_id,
                "yield_seconds": 5,
                "idempotency_key": idem,
            },
            principal,
        )
        return await service._finish_if_pending(receipt, principal, wait_seconds=10)

    @router.websocket("/api/vps-terminal/sessions/{session_id}/ws")
    async def terminal_websocket(websocket: WebSocket, session_id: str):
        def _auth_ws():
            panel = auth.panel_websocket(websocket)
            scoped = in_resource(store, panel, "execution_sessions", session_id)
            row = runtime.execution_sessions.row(session_id, scoped)
            if not row.get("vps_id"):
                raise DevError("VPS_SESSION_REQUIRED", "此终端通道仅适用于受管 VPS 会话", 403)
            runtime.vps.require(row["vps_id"], scoped, "execute")
            return scoped

        try:
            principal = await store.run(_auth_ws)
        except DevError:
            await websocket.close(code=4403)
            return

        await websocket.accept()
        service.active_sockets.add(websocket)
        stop = asyncio.Event()

        async def _pump_output():
            cursor = 0
            try:
                while not stop.is_set():
                    receipt = await runtime.invoke(
                        "session",
                        {
                            "operation": "read",
                            "session_id": session_id,
                            "cursor": cursor,
                            "limit": 32768,
                            "yield_seconds": 1,
                        },
                        principal,
                    )
                    data = await service._finish_if_pending(receipt, principal, wait_seconds=5)
                    chunk = data.get("data", "")
                    next_cursor = data.get("cursor", cursor)
                    if chunk or next_cursor != cursor:
                        cursor = next_cursor
                        await websocket.send_json(
                            {
                                "type": "output",
                                "data": chunk,
                                "cursor": cursor,
                                "lost_bytes": data.get("lost_bytes", 0),
                            }
                        )
                    if data.get("state") in {"closed", "lost", "expired", "failed"}:
                        await websocket.send_json({"type": "state", "state": data["state"]})
                        break
                    await asyncio.sleep(0.15)
            except Exception:
                stop.set()

        pump = asyncio.create_task(_pump_output())
        try:
            while not stop.is_set():
                raw = await websocket.receive_text()
                frame = json.loads(raw)
                kind = frame.get("type")
                if kind == "ping":
                    await websocket.send_json({"type": "pong"})
                elif kind == "input" and isinstance(frame.get("data"), str) and frame["data"]:
                    principal = await store.run(_auth_ws)
                    idem = frame.get("idempotency_key") or f"ws-in-{uuid.uuid4().hex}"
                    receipt = await runtime.invoke(
                        "session",
                        {
                            "operation": "write",
                            "session_id": session_id,
                            "data": frame["data"],
                            "yield_seconds": 2,
                            "idempotency_key": idem,
                        },
                        principal,
                    )
                    await service._finish_if_pending(receipt, principal, wait_seconds=5)
                elif kind == "resize":
                    principal = await store.run(_auth_ws)
                    rows = int(frame.get("rows", 24))
                    cols = int(frame.get("cols", 80))
                    receipt = await runtime.invoke(
                        "session",
                        {
                            "operation": "resize",
                            "session_id": session_id,
                            "rows": rows,
                            "cols": cols,
                            "yield_seconds": 2,
                            "idempotency_key": f"ws-rsz-{uuid.uuid4().hex}",
                        },
                        principal,
                    )
                    await service._finish_if_pending(receipt, principal, wait_seconds=5)
        except DevError:
            with contextlib.suppress(Exception):
                await websocket.close(code=4403)
        except (WebSocketDisconnect, ValueError):
            pass
        finally:
            service.active_sockets.discard(websocket)
            stop.set()
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pump

    return router
