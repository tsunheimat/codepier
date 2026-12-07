"""Regression suite for CodePier v2.2.1 post-sync fixes & strict unified `query`/`act` hardening."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import uuid

import pytest
import websockets

from hub import keyring
from shared.core_contracts import CORE_INSTRUCTIONS
from shared.util import atomic_json
from tests.catalog_assertions import NATIVE_CATALOG
from tests.routing_support import FAKE_RCH
from tests.workspace_stack import workspace_stack


@pytest.fixture(scope="module")
def hardened_stack(tmp_path_factory):
    base = tmp_path_factory.mktemp("v221-hardened")
    maint_dir = base / "panel-updater"
    maint_dir.mkdir(parents=True)
    sock_path = maint_dir / "updater.sock"
    old_sock = os.environ.get("HUB_PANEL_UPDATE_SOCKET")
    os.environ["HUB_PANEL_UPDATE_SOCKET"] = str(sock_path)
    try:
        with workspace_stack(base / "stack") as server:
            server.maintenance_marker = maint_dir / "maintenance.json"
            yield server
    finally:
        if old_sock is None:
            os.environ.pop("HUB_PANEL_UPDATE_SOCKET", None)
        else:
            os.environ["HUB_PANEL_UPDATE_SOCKET"] = old_sock


def _install_fake_ssh_with_tmux(server, tmux_state_dir: Path) -> None:
    fake_ssh = server.bin / "ssh"
    fake_ssh.write_text(
        "#!" + sys.executable + "\n"
        "import os, re, shlex, sys\n"
        "from pathlib import Path\n"
        f"TMUX_DIR = Path({str(tmux_state_dir)!r})\n"
        "if '--' not in sys.argv or sys.argv[sys.argv.index('--') + 1] != 'fixture':\n"
        "    raise SystemExit(255)\n"
        "cmd = sys.argv[-1]\n"
        "inner = shlex.split(cmd)[-1] if cmd.startswith(('sh -c ', 'bash -c ')) else cmd\n"
        "if 'command -v tmux' in inner and 'exit 127' in inner:\n"
        "    sys.stdout.write('/usr/bin/tmux\\ntmux 3.4\\n')\n"
        "    raise SystemExit(0)\n"
        "m = re.search(r'-L\\s+([^\\s]+)\\s+-f\\s+/dev/null\\s+(.*)', inner)\n"
        "if m:\n"
        "    sock = m.group(1).strip(\"'\")\n"
        "    rest = m.group(2)\n"
        "    sfile = TMUX_DIR / (sock + '.log')\n"
        "    if rest.startswith('has-session'):\n"
        "        if sfile.exists():\n"
        "            raise SystemExit(0)\n"
        "        sys.stderr.write(\"can't find session\\n\")\n"
        "        raise SystemExit(1)\n"
        "    if 'new-session -d -s' in rest:\n"
        "        sfile.write_text('TMUX-INIT-READY\\n', encoding='utf-8')\n"
        "        raise SystemExit(0)\n"
        "    if rest.startswith('capture-pane'):\n"
        "        sys.stdout.write(sfile.read_text(encoding='utf-8') if sfile.exists() else '')\n"
        "        raise SystemExit(0)\n"
        "    if rest.startswith('kill-session'):\n"
        "        sfile.unlink(missing_ok=True)\n"
        "        raise SystemExit(0)\n"
        "    if rest.startswith('attach-session'):\n"
        "        os.execv('/bin/sh', ['sh'])\n"
        "os.execv('/bin/sh', ['sh', '-c', cmd])\n",
        encoding="utf-8",
    )
    fake_ssh.chmod(0o700)


# ---------------------------------------------------------------------------
# Part 1 (1-4): Terminal WebSocket Auth, Maintenance Health/Drain, Close Exemption & SFTP Timeout Rollback
# ---------------------------------------------------------------------------


def test_part1_terminal_websocket_auth_origin_and_io(hardened_stack, tmp_path):
    server = hardened_stack
    vps_id = "a" * 32
    tmux_dir = tmp_path / "ws-tmux"
    tmux_dir.mkdir()
    _install_fake_ssh_with_tmux(server, tmux_dir)

    opened = server.must(
        server.client.post(
            f"/api/spaces/alice/vps/{vps_id}/terminal/sessions",
            json={
                "persistence": "tmux",
                "rows": 24,
                "cols": 80,
                "idempotency_key": uuid.uuid4().hex,
            },
        )
    )
    sid = opened["session_id"]
    cookie_val = server.client.cookies.get("rd_session")
    assert cookie_val
    ws_url = f"ws://127.0.0.1:{server.port}/api/vps-terminal/sessions/{sid}/ws"

    async def exercise_ws():
        # 1. Missing session cookie is rejected cleanly (never HTTP 500).
        with pytest.raises(Exception) as unauth_exc:
            async with websockets.connect(ws_url, origin=server.url) as ws_unauth:
                await ws_unauth.recv()
        status_unauth = getattr(getattr(unauth_exc.value, "response", None), "status_code", None)
        assert status_unauth != 500

        # 2. Cross-origin WebSocket attempt is rejected cleanly (CSWSH guard).
        with pytest.raises(Exception) as origin_exc:
            async with websockets.connect(
                ws_url,
                origin="https://evil.example",
                additional_headers={"Cookie": f"rd_session={cookie_val}"},
            ) as ws_bad_origin:
                await ws_bad_origin.recv()
        status_origin = getattr(getattr(origin_exc.value, "response", None), "status_code", None)
        assert status_origin != 500

        # 3. Valid panel cookie + matching Origin connects, handles ping/pong, and streams live PTY output!
        async with websockets.connect(
            ws_url,
            origin=server.url,
            additional_headers={"Cookie": f"rd_session={cookie_val}"},
        ) as ws:
            await ws.send(json.dumps({"type": "ping"}))
            seen_pong = False
            await ws.send(
                json.dumps(
                    {
                        "type": "input",
                        "data": "printf 'WS-PTY-ROUNDTRIP-OK\\n'\n",
                        "idempotency_key": uuid.uuid4().hex,
                    }
                )
            )
            collected = ""
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline and (not seen_pong or "WS-PTY-ROUNDTRIP-OK" not in collected):
                raw = await asyncio.wait_for(ws.recv(), timeout=4.0)
                msg = json.loads(raw)
                if msg.get("type") == "pong":
                    seen_pong = True
                elif msg.get("type") == "output":
                    collected += msg.get("data", "")
            assert seen_pong is True
            assert "WS-PTY-ROUNDTRIP-OK" in collected

    try:
        asyncio.run(exercise_ws())
    finally:
        server.client.post(f"/api/vps-terminal/sessions/{sid}/close", json={})


def test_part1_maintenance_healthz_drainage_and_terminal_close_exemption(hardened_stack, tmp_path):
    server = hardened_stack
    vps_id = "a" * 32
    marker: Path = server.maintenance_marker
    tmux_dir = tmp_path / "maint-tmux"
    tmux_dir.mkdir()
    _install_fake_ssh_with_tmux(server, tmux_dir)

    def _wait_healthz_drained(timeout: float = 8.0) -> dict:
        deadline = time.monotonic() + timeout
        last_pu: dict = {}
        while time.monotonic() < deadline:
            resp = server.client.get("/healthz")
            assert resp.status_code == 200, resp.text
            last_pu = resp.json()["panel_update"]
            assert last_pu["maintenance"] is True
            if last_pu["drain_ready"] is True:
                return last_pu
            time.sleep(0.1)
        raise AssertionError(f"/healthz did not reach drain_ready within {timeout}s: {last_pu}")

    try:
        # 1. With NO terminals open, creating the maintenance marker keeps /healthz 200 and reports drain_ready=True!
        marker.write_text('{"updating": true}\n', encoding="utf-8")
        pu_idle = _wait_healthz_drained()
        assert pu_idle["drain_ready"] is True
        assert pu_idle["phase"] == "drain_ready"
        assert server.client.get("/readyz").status_code == 503

        # 2. Lift maintenance, open an active VPS terminal session, then enter maintenance again.
        marker.unlink()
        opened = server.must(
            server.client.post(
                f"/api/spaces/alice/vps/{vps_id}/terminal/sessions",
                json={
                    "persistence": "tmux",
                    "rows": 24,
                    "cols": 80,
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )
        sid = opened["session_id"]

        marker.write_text('{"updating": true}\n', encoding="utf-8")
        # While terminal session is active, /healthz returns 200 with drain_ready=False (phase='draining').
        h_busy = server.client.get("/healthz")
        assert h_busy.status_code == 200, h_busy.text
        pu_busy = h_busy.json()["panel_update"]
        assert pu_busy["maintenance"] is True
        assert pu_busy["drain_ready"] is False
        assert pu_busy["phase"] == "draining"

        # New session opens and MCP commands are blocked with 503 PANEL_UPDATING during maintenance.
        blocked_open = server.client.post(
            f"/api/spaces/alice/vps/{vps_id}/terminal/sessions",
            json={
                "persistence": "tmux",
                "rows": 24,
                "cols": 80,
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        assert blocked_open.status_code == 503
        assert blocked_open.json()["error"]["code"] == "PANEL_UPDATING"

        # 3. Authorized terminal close succeeds during maintenance (exempted at both middleware & admission layers)!
        close_resp = server.client.post(f"/api/vps-terminal/sessions/{sid}/close", json={})
        assert close_resp.status_code == 200, close_resp.text
        assert close_resp.json()["state"] == "closed"

        # Once the terminal session is closed, /healthz observes successful drainage!
        pu_drained = _wait_healthz_drained()
        assert pu_drained["drain_ready"] is True
        assert pu_drained["phase"] == "drain_ready"
    finally:
        marker.unlink(missing_ok=True)


def test_part1_sftp_upload_timeout_triggers_remote_rollback(hardened_stack, tmp_path):
    server = hardened_stack
    vps_id = "a" * 32
    target = f"vps:{vps_id}"
    remote_fs = tmp_path / "sftp-timeout-remote"
    remote_fs.mkdir()
    batch_log = tmp_path / "sftp-batches.jsonl"

    # Fault-injected fake `sftp`: during `put`, creates remote directory + `artifact.part`, then hangs past timeout!
    # On cleanup (`-rm` / `-rmdir`), executes immediately and removes the partial remote files.
    fake_sftp = server.bin / "sftp"
    fake_sftp.write_text(
        "#!" + sys.executable + "\n"
        "import json, os, shlex, shutil, sys, time\n"
        "from pathlib import Path\n"
        f"ROOT = Path({str(remote_fs)!r})\n"
        f"LOG = Path({str(batch_log)!r})\n"
        "if '--' not in sys.argv or sys.argv[sys.argv.index('--') + 1] != 'fixture':\n"
        "    raise SystemExit(255)\n"
        "lines = [ln.strip() for ln in sys.stdin.read().splitlines() if ln.strip()]\n"
        "with LOG.open('a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(lines) + '\\n')\n"
        "def map_remote(p):\n"
        "    out = ROOT / p.lstrip('/')\n"
        "    out.parent.mkdir(parents=True, exist_ok=True)\n"
        "    return out\n"
        "for raw in lines:\n"
        "    ignore = raw.startswith('-')\n"
        "    line = raw[1:].strip() if ignore else raw\n"
        "    parts = shlex.split(line)\n"
        "    op = parts[0]\n"
        "    try:\n"
        "        if op == 'mkdir':\n"
        "            map_remote(parts[1]).mkdir(exist_ok=False)\n"
        "        elif op == 'chmod':\n"
        "            os.chmod(map_remote(parts[2]), int(parts[1], 8))\n"
        "        elif op == 'put':\n"
        "            shutil.copyfile(parts[1], map_remote(parts[2]))\n"
        "            time.sleep(12.0)\n"
        "        elif op == 'rm':\n"
        "            map_remote(parts[1]).unlink()\n"
        "        elif op == 'rmdir':\n"
        "            map_remote(parts[1]).rmdir()\n"
        "    except Exception:\n"
        "        if not ignore:\n"
        "            raise SystemExit(1)\n",
        encoding="utf-8",
    )
    fake_sftp.chmod(0o700)

    payload = b"timeout-rollback-payload\n" * 16
    (server.project_root / "timeout.bundle").write_bytes(payload)
    reg = server.mcp(
        "act",
        {
            "action": "artifact",
            "project": "codepier",
            "path": "timeout.bundle",
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    if reg.get("pending"):
        reg = server.finish(reg)

    # Trigger SFTP stage with minimum 5s timeout while `put` sleeps 12s -> times out after creating remote files!
    stage_err = server.mcp(
        "act",
        {
            "action": "vps_stage",
            "project": "codepier",
            "target": target,
            "timeout_seconds": 5,
            "args": {"artifact_id": reg["artifact_id"]},
            "idempotency_key": uuid.uuid4().hex,
        },
        expect_error=True,
    )
    assert stage_err["error"]["code"] == "VPS_STAGE_TIMEOUT"
    op_id = stage_err["error"]["operation_id"]
    final_op = server.must(server.client.get(f"/api/operations/{op_id}"))
    assert final_op["state"] == "failed"
    assert final_op["result"]["error"]["code"] == "VPS_STAGE_TIMEOUT"

    # Verify both batches ran (1st: upload `put`, 2nd: cleanup `-rm` & `-rmdir`) and remote /tmp is clean!
    recorded_batches = [json.loads(line) for line in batch_log.read_text(encoding="utf-8").splitlines()]
    assert len(recorded_batches) == 2
    assert any(cmd.startswith("put ") for cmd in recorded_batches[0])
    assert any(cmd.startswith("-rm ") for cmd in recorded_batches[1])
    assert any(cmd.startswith("-rmdir ") for cmd in recorded_batches[1])
    tmp_dir = remote_fs / "tmp"
    remaining = list(tmp_dir.iterdir()) if tmp_dir.exists() else []
    assert remaining == []


# ---------------------------------------------------------------------------
# Part 2: Plaintext Output Persistence in SQLite (No Output Encryption)
# ---------------------------------------------------------------------------


def test_part2_plaintext_output_persistence_in_sqlite(hardened_stack):
    server = hardened_stack
    marker = "part2-plain-sqlite-" + uuid.uuid4().hex
    res = server.mcp(
        "act",
        {
            "action": "exec",
            "project": "codepier",
            "command": f"printf '{marker}'",
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    op_id = res["operation_id"]
    if res.get("pending"):
        server.finish(res)

    db_file = next(
        p
        for p in sorted(server.hubdir.iterdir())
        if p.is_file() and p.read_bytes()[:16] == b"SQLite format 3\x00"
    )
    conn = sqlite3.connect(str(db_file))
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(operations)")}
        tail_cols = {r[1] for r in conn.execute("PRAGMA table_info(operation_output_tails)")}
        assert "sealed_output" not in cols
        assert "sealed_output" not in tail_cols
        row = conn.execute("SELECT output, result FROM operations WHERE id=?", (op_id,)).fetchone()
        assert row is not None
        assert row[0] == marker
        assert marker in row[1]
    finally:
        conn.close()
    assert ("operations", "sealed_output") not in keyring.CIPHER_COLUMNS
    assert ("operation_output_tails", "sealed_output") not in keyring.CIPHER_COLUMNS


# ---------------------------------------------------------------------------
# Part 3: Strict `query`/`act` Boundary, Translation, Test/RCH Workflow, Authorization & Discovery
# ---------------------------------------------------------------------------


def test_part3_query_cannot_execute_and_strict_translation_rejects_overrides(hardened_stack):
    server = hardened_stack

    # Snapshot operation count so we can prove failed `query` attempts admit zero operations.
    before_ops = len(server.must(server.client.get("/api/operations"))["operations"])

    forbidden_queries = [
        # Direct execution/session/probe/cancel actions rejected on `query`
        {"action": "exec", "project": "codepier", "args": {"command": "echo pwn"}},
        {"action": "session", "view": "open", "project": "codepier"},
        {"action": "session", "view": "status", "args": {"session_id": "a" * 32}},
        {"action": "session", "view": "read", "args": {"session_id": "a" * 32}},
        {"action": "vps_tmux_probe", "args": {"target": "vps:" + "a" * 32}},
        {"action": "targets", "view": "tmux", "args": {"target": "vps:" + "a" * 32}},
        {"action": "cancel", "ids": ["a" * 32]},
        {"action": "search", "view": "cancel", "project": "codepier", "args": {"search_id": "a" * 32}},
        # Attempted `args.operation` / `args.options` / baseline smuggling through valid `query` actions
        {"action": "project", "project": "codepier", "args": {"operation": "worktree_create"}},
        {"action": "project", "project": "codepier", "args": {"capture_baseline": True}},
        {"action": "job", "args": {"operation": "validate", "project": "codepier"}},
        {"action": "job", "ids": ["a" * 32], "args": {"operation": "cancel"}},
        {"action": "file", "project": "codepier", "path": "README.md", "args": {"options": {"path": "x"}}},
        # Unexpected top-level fields on `query` (e.g. `command` or `target`)
        {"action": "project", "command": "id"},
        {"action": "vps", "target": "vps:" + "a" * 32},
    ]
    for bad in forbidden_queries:
        err = server.mcp("query", bad, expect_error=True)
        assert err["error"]["code"] == "INVALID_ARGUMENTS", (bad, err)

    after_ops = len(server.must(server.client.get("/api/operations"))["operations"])
    assert after_ops == before_ops

    # Strict `act` translation: reject `args.operation` overrides, duplicate top-level/args fields, and bad types without 500s!
    invalid_acts = [
        # `args.operation` attempting to turn `session.status` into `session.open`
        {
            "action": "session",
            "view": "status",
            "target": "vps:" + "a" * 32,
            "args": {"operation": "open"},
            "idempotency_key": uuid.uuid4().hex,
        },
        # Duplicate `project`, `target`, `idempotency_key`, and `ids`/`operation_ids`
        {
            "action": "exec",
            "project": "codepier",
            "command": "true",
            "args": {"project": "other"},
            "idempotency_key": uuid.uuid4().hex,
        },
        {
            "action": "vps_tmux_probe",
            "target": "vps:" + "a" * 32,
            "args": {"target": "vps:" + "a" * 32},
            "idempotency_key": uuid.uuid4().hex,
        },
        {
            "action": "exec",
            "project": "codepier",
            "command": "true",
            "idempotency_key": uuid.uuid4().hex,
            "args": {"idempotency_key": uuid.uuid4().hex},
        },
        {
            "action": "cancel",
            "ids": ["a" * 32],
            "args": {"operation_ids": ["b" * 32]},
        },
        # Invalid `args.action` on an action that does not take `args.action`
        {
            "action": "session",
            "view": "status",
            "args": {"session_id": "a" * 32, "action": "open"},
        },
        # Schema validation error (invalid workspace_id pattern) returns INVALID_ARGUMENTS, not HTTP 500
        {
            "action": "exec",
            "project": "codepier",
            "workspace_id": "not-a-hex32",
            "command": "true",
            "idempotency_key": uuid.uuid4().hex,
        },
    ]
    for bad_act in invalid_acts:
        err = server.mcp("act", bad_act, expect_error=True)
        assert err["error"]["code"] == "INVALID_ARGUMENTS", (bad_act, err)

    # Legitimate `args.action="git"` on `act(action="exec")` continues to succeed!
    git_ok = server.mcp(
        "act",
        {
            "action": "exec",
            "project": "codepier",
            "args": {"action": "git", "argv": ["git", "--version"]},
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    git_op_id = git_ok["operation_id"]
    if git_ok.get("pending"):
        git_ok = server.finish(git_ok)
    assert "git version" in git_ok["output"]
    git_op_data = server.must(server.client.get(f"/api/operations/{git_op_id}"))["result"]["data"]
    assert git_op_data["exit_code"] == 0
    assert git_op_data["route"]["family"] == "git"


def test_part3_authorization_separation_readonly_and_vps_isolation(hardened_stack, tmp_path):
    server = hardened_stack
    vps_id = "a" * 32
    target = f"vps:{vps_id}"
    tmux_dir = tmp_path / "auth-tmux"
    tmux_dir.mkdir()
    _install_fake_ssh_with_tmux(server, tmux_dir)

    def make_conn(label: str, policy: dict) -> dict:
        prof = server.must(
            server.client.post(
                "/api/spaces/alice/profiles",
                json={"label": label, "policy": policy, "idempotency_key": uuid.uuid4().hex},
            )
        )
        return server.must(
            server.client.post(
                "/api/spaces/alice/connections",
                json={
                    "name": label + " conn",
                    "profile_id": prof["id"],
                    "profile_version": prof["version"],
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )

    ro_conn = make_conn(
        "ReadOnlyProject",
        {"project_rules": [{"projects": ["project"], "actions": ["read"]}]},
    )
    ro_plus_vps_conn = make_conn(
        "ReadOnlyProjectPlusVPS",
        {
            "project_rules": [{"projects": ["project"], "actions": ["read"]}],
            "vps_rules": [{"vps": [vps_id]}],
        },
    )
    proj_exec_no_vps_conn = make_conn(
        "ProjectExecNoVPS",
        {"project_rules": [{"projects": ["project"], "actions": ["read", "write", "execute"]}]},
    )

    # 1. Read-only project connection can read files & list empty VPS inventory, but CANNOT execute or edit locally!
    ro_file = server.mcp(
        "query",
        {"action": "file", "project": "codepier", "path": "README.md", "limit": 5},
        token=ro_conn["token"],
    )
    assert "Workspace integration fixture" in ro_file["content"]
    ro_vps = server.mcp("query", {"action": "vps"}, token=ro_conn["token"])
    assert ro_vps["vps"] == [] and ro_vps["total"] == 0

    ro_exec_denied = server.mcp(
        "act",
        {
            "action": "exec",
            "project": "codepier",
            "command": "echo forbidden",
            "idempotency_key": uuid.uuid4().hex,
        },
        token=ro_conn["token"],
        expect_error=True,
    )
    assert ro_exec_denied["error"]["code"] == "WORKSPACE_POLICY_DENIED"

    # 2. VPS access grants whole-VPS Shell (`target="vps:..."`), but DOES NOT grant execution on the read-only local project!
    vps_ok = server.mcp(
        "act",
        {
            "action": "exec",
            "target": target,
            "command": "printf 'whole-vps-ok'",
            "idempotency_key": uuid.uuid4().hex,
        },
        token=ro_plus_vps_conn["token"],
    )
    if vps_ok.get("pending"):
        vps_ok = server.finish(vps_ok)
    assert "whole-vps-ok" in vps_ok["output"]

    local_denied_despite_vps = server.mcp(
        "act",
        {
            "action": "exec",
            "project": "codepier",
            "command": "printf 'should-not-run-locally'",
            "idempotency_key": uuid.uuid4().hex,
        },
        token=ro_plus_vps_conn["token"],
        expect_error=True,
    )
    assert local_denied_despite_vps["error"]["code"] == "WORKSPACE_POLICY_DENIED"

    local_test_denied_despite_vps = server.mcp(
        "act",
        {
            "action": "exec",
            "project": "codepier",
            "args": {"action": "test", "argv": [sys.executable, "-c", "print('no')"]},
            "idempotency_key": uuid.uuid4().hex,
        },
        token=ro_plus_vps_conn["token"],
        expect_error=True,
    )
    assert local_test_denied_despite_vps["error"]["code"] == "WORKSPACE_POLICY_DENIED"

    # 3. Permission-filtered unified discovery (`/mcp?catalog=unified` `tools/list` and `query(action='help')`)
    def list_unified(tok: str) -> dict[str, dict]:
        resp = server.client.post(
            "/mcp?catalog=unified",
            headers={
                "Authorization": f"Bearer {tok}",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert resp.status_code == 200
        return {t["name"]: t for t in resp.json()["result"]["tools"]}

    ro_tools = list_unified(ro_conn["token"])
    ro_act_enum = set(ro_tools["act"]["inputSchema"]["properties"]["action"]["enum"])
    assert ro_act_enum == {"conversations"}
    assert "execution_options" not in ro_tools["query"]["inputSchema"]["properties"]["action"]["enum"]

    ro_vps_tools = list_unified(ro_plus_vps_conn["token"])
    ro_vps_act_enum = set(ro_vps_tools["act"]["inputSchema"]["properties"]["action"]["enum"])
    assert {"exec", "session", "vps_tmux_probe", "vps_stage", "cancel"} <= ro_vps_act_enum
    assert {"edit", "baseline", "worktree", "rch_job", "validate"}.isdisjoint(ro_vps_act_enum)

    proj_only_tools = list_unified(proj_exec_no_vps_conn["token"])
    proj_only_act_enum = set(proj_only_tools["act"]["inputSchema"]["properties"]["action"]["enum"])
    assert {"exec", "session", "edit", "baseline", "worktree", "rch_job"} <= proj_only_act_enum
    assert {"vps_tmux_probe", "vps_stage"}.isdisjoint(proj_only_act_enum)

    # `query(action='help')` filters its catalog and rejects help on actions unavailable to the connection!
    ro_help = server.mcp("query", {"action": "help"}, token=ro_conn["token"])
    assert set(ro_help["catalog"]["act"]) == {"conversations"}
    server.mcp(
        "query",
        {"action": "help", "args": {"tool": "act", "action": "exec"}},
        token=ro_conn["token"],
        expect_error=True,
    )


def test_part3_test_workflow_rch_hooks_no_rerun_and_defaults_and_sessions(hardened_stack, tmp_path):
    server = hardened_stack
    vps_id = "a" * 32
    target = f"vps:{vps_id}"
    tmux_dir = tmp_path / "workflow-tmux"
    tmux_dir.mkdir()
    _install_fake_ssh_with_tmux(server, tmux_dir)

    # Install deterministic FAKE_RCH on the Runner so we can verify mandatory RCH test hooks end-to-end!
    fake_rch = server.directory / "fake-rch"
    fake_rch.write_text("#!" + sys.executable + "\n" + FAKE_RCH, encoding="utf-8")
    fake_rch.chmod(0o700)
    rch_count_file = fake_rch.with_suffix(".count")
    rch_state_dir = server.directory / "rch-state"
    rch_state_dir.mkdir(exist_ok=True)

    server.stop_agent()
    server.config["rch"] = {"enabled": True, "executable": str(fake_rch)}
    server.config["shell"]["env"]["RCH_STATE_HOME"] = str(rch_state_dir)
    atomic_json(server.config_path, server.config)
    server.start_agent()

    counter_file = server.project_root / "test_counter.txt"
    test_script = server.project_root / "run_unit_check.py"
    test_script.write_text(
        "from pathlib import Path\n"
        "p = Path('test_counter.txt')\n"
        "n = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "print(f'UNIT-RUN-COUNT={n}')\n",
        encoding="utf-8",
    )

    # Configure a named test recipe AND a mandatory `require_rch` hook on `actions=['test']`!
    exec_cfg = server.must(
        server.client.put(
            "/api/spaces/alice/execution",
            json={
                "expected_version": 0,
                "idempotency_key": uuid.uuid4().hex,
                "settings": {
                    "tests": [
                        {
                            "name": "unit-check",
                            "argv": [sys.executable, "run_unit_check.py"],
                            "cwd": ".",
                            "timeout_seconds": 120,
                            "description": "Configured Python unit check",
                        }
                    ],
                    "hooks": [
                        {
                            "name": "mandatory-rch-tests",
                            "actions": ["test"],
                            "handler": "require_rch",
                        }
                    ],
                },
            },
        )
    )
    assert exec_cfg

    try:
        # 1. `query(action="project", view="tests", project="codepier")` lists configured tests & RCH route!
        tests_view = server.mcp(
            "query",
            {"action": "project", "view": "tests", "project": "codepier"},
        )
        names = [t["name"] for t in tests_view["tests"]]
        assert "unit-check" in names

        # Configured test enforces reviewed cwd/env (`TEST_COMMAND_OVERRIDE` if caller tries to inject `env`)!
        override_err = server.mcp(
            "act",
            {
                "action": "exec",
                "project": "codepier",
                "args": {"action": "test", "task": "unit-check", "env": {"BAD": "1"}},
                "idempotency_key": uuid.uuid4().hex,
            },
            expect_error=True,
        )
        assert override_err["error"]["code"] == "TEST_COMMAND_OVERRIDE"

        # 2. Named test `act(action="exec", args={"action":"test","task":"unit-check"})` runs via RCH!
        named_run = server.mcp(
            "act",
            {
                "action": "exec",
                "project": "codepier",
                "args": {"action": "test", "task": "unit-check"},
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        named_op_id = named_run["operation_id"]
        if named_run.get("pending"):
            named_run = server.finish(named_run)
        named_op_data = server.must(server.client.get(f"/api/operations/{named_op_id}"))["result"]["data"]
        assert named_op_data["route"]["family"] == "test"
        assert named_op_data["provider"] == "rch"
        assert named_op_data["exit_code"] == 0
        assert "UNIT-RUN-COUNT=1" in named_run["output"]
        assert counter_file.read_text(encoding="utf-8") == "1"
        assert len(rch_count_file.read_text(encoding="utf-8").splitlines()) == 1

        # Observe original RCH job via `act(action="rch_job")` without replaying the test!
        rch_observed = server.mcp(
            "act",
            {
                "action": "rch_job",
                "project": "codepier",
                "args": {"original_operation_id": named_op_id, "action": "observe"},
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        if rch_observed.get("pending"):
            rch_observed = server.finish(rch_observed)
        assert counter_file.read_text(encoding="utf-8") == "1"

        # 3. Querying results via `query(action="job", ids=[named_op_id])` (default view='get') NEVER reruns work!
        inspected = server.mcp("query", {"action": "job", "ids": [named_op_id]})
        assert inspected["operations"][0]["operation_id"] == named_op_id
        assert "UNIT-RUN-COUNT=1" in inspected["operations"][0]["output"]
        assert counter_file.read_text(encoding="utf-8") == "1"
        assert len(rch_count_file.read_text(encoding="utf-8").splitlines()) == 1

        # 4. Explicit argv test `act(action="exec", args={"action":"test","argv":[...]})` retains `family='test'` & RCH!
        argv_run = server.mcp(
            "act",
            {
                "action": "exec",
                "project": "codepier",
                "args": {"action": "test", "argv": [sys.executable, "run_unit_check.py"]},
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        argv_op_id = argv_run["operation_id"]
        if argv_run.get("pending"):
            argv_run = server.finish(argv_run)
        argv_op_data = server.must(server.client.get(f"/api/operations/{argv_op_id}"))["result"]["data"]
        assert argv_op_data["route"]["family"] == "test"
        assert argv_op_data["provider"] == "rch"
        assert argv_op_data["exit_code"] == 0
        assert "UNIT-RUN-COUNT=2" in argv_run["output"]
        assert counter_file.read_text(encoding="utf-8") == "2"

        # 5. Cancellation via `act(action="cancel", ids=[...])` and unified follow-up `next_call` hints!
        slow = server.mcp(
            "act",
            {
                "action": "exec",
                "project": "codepier",
                "command": "sleep 30",
                "wait": 0,
                "args": {"yield_seconds": 0},
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        slow_id = slow["operation_id"]
        if slow.get("pending") and slow.get("next_call"):
            assert slow["next_call"]["name"] == "query"
            assert slow["next_call"]["arguments"]["action"] == "job"
            assert slow["next_call"]["arguments"]["ids"] == [slow_id]
        cancelled = server.mcp("act", {"action": "cancel", "ids": [slow_id]})
        assert cancelled["operations"][0]["operation_id"] == slow_id
        assert cancelled["operations"][0]["cancel_requested"] is True

        # 6. Upstream defaults for `query(action="project")` and `query(action="job")`!
        proj_list = server.mcp("query", {"action": "project"})
        assert isinstance(proj_list.get("projects"), list) and any(
            p["alias"] == "codepier" for p in proj_list["projects"]
        )
        proj_open = server.mcp("query", {"action": "project", "project": "codepier"})
        assert proj_open["workspace"]["project"] == "codepier"
        assert "context_id" in proj_open
        assert not proj_open.get("baseline_ref")

        job_list = server.mcp("query", {"action": "job"})
        assert isinstance(job_list.get("operations"), list) and len(job_list["operations"]) >= 2

        # 7. SSH `tmux` probe under `act(action="vps_tmux_probe")` and full `act(action="session")` lifecycle!
        probe = server.mcp(
            "act",
            {
                "action": "vps_tmux_probe",
                "target": target,
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        if probe.get("pending"):
            probe = server.finish(probe)
        assert probe["available"] is True and probe["version"] == "3.4"

        sess_open = server.finish(
            server.mcp(
                "act",
                {
                    "action": "session",
                    "view": "open",
                    "project": "codepier",
                    "args": {"mode": "persistent_shell"},
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )
        sess_id = sess_open["session_id"]

        sess_status = server.finish(
            server.mcp(
                "act",
                {"action": "session", "view": "status", "args": {"session_id": sess_id}},
            )
        )
        assert sess_status["state"] == "active"

        sess_close = server.finish(
            server.mcp(
                "act",
                {
                    "action": "session",
                    "view": "close",
                    "args": {"session_id": sess_id},
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )
        assert sess_close["state"] == "closed"

        # 8. Unified `initialize` instructions vs intact default `/mcp` 18-tool catalog & instructions!
        headers = {
            "Authorization": f"Bearer {server.pat}",
            "Accept": "application/json, text/event-stream",
        }
        init_unified = server.client.post(
            "/mcp?catalog=unified",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
            },
        ).json()["result"]["instructions"]
        assert "query(action='project'" in init_unified
        assert "act(action='session'" in init_unified
        assert "act(action='vps_tmux_probe'" in init_unified

        init_default = server.client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 11,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
            },
        ).json()["result"]["instructions"]
        assert init_default == CORE_INSTRUCTIONS

        default_list = server.client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 12, "method": "tools/list"},
        ).json()["result"]["tools"]
        assert {t["name"] for t in default_list} == NATIVE_CATALOG
    finally:
        # Reset space execution settings cleanly so subsequent tests see default device routing.
        cur_ver = exec_cfg.get("version", 1)
        server.client.put(
            "/api/spaces/alice/execution",
            json={
                "expected_version": cur_ver,
                "idempotency_key": uuid.uuid4().hex,
                "settings": {"tests": [], "hooks": []},
            },
        )
