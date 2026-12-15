"""Verification suite for CodePier v2.2 selective upstream sync & v2.1 architectural adaptations."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import sys
import time
import uuid

import pytest

from agent.filesystem import FileEngine
import agent.git_freshness as gf_mod
from agent.journal import Journal
from agent.memory_relief import MemoryRelief, MemorySample, configure, sample_memory
from agent.resource_queue import Claim, ResourceQueue
from agent.send_priority import PrioritySendLock, is_bulk
from agent.ssh_terminal_tmux import TmuxReference, parse_tmux_probe, trim_utf8_scrollback
from agent.vps_artifact_stage import StageArtifact, stage_artifact
from hub import keyring
from shared.crypto import digest
from shared.file_publish import publish_new_file
from shared.mcp_protocol import TRUSTED_CLIENT_HOSTS
from tests.catalog_assertions import NATIVE_CATALOG
from tests.workspace_stack import workspace_stack

@pytest.fixture(scope="module")
def shared_v22_stack(tmp_path_factory):
    with workspace_stack(tmp_path_factory.mktemp("v22-shared-stack")) as server:
        yield server


# ---------------------------------------------------------------------------
# Track 1: OAuth, Security, Health Split & Encrypted Operation Outputs
# ---------------------------------------------------------------------------


def test_track1_trusted_hosts_and_antigravity_link_recovery(shared_v22_stack):
    for expected in (
        "chatgpt.com",
        "claude.ai",
        "grok.com",
        "gemini.google.com",
        "antigravity.google",
        "antigravity.google.com",
    ):
        assert expected in TRUSTED_CLIENT_HOSTS

    # Register an Antigravity client and verify 303 recovery of damaged 'h ttps://' callback URI
    client = shared_v22_stack.client
    reg = client.post(
        "/oauth/register",
        json={
            "client_name": "Antigravity IDE",
            "redirect_uris": ["https://antigravity.google/oauth-callback"],
        },
    )
    if reg.status_code == 201:
        cid = reg.json()["client_id"]
        resp = client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "h ttps://antigravity.google/oauth-callback",
                "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
                "code_challenge_method": "S256",
                "state": "st_ag_123",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert "redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback" in resp.headers["location"]


def test_track1_livez_readyz_public_revoke_and_plaintext_outputs(shared_v22_stack):
    if True:
        server = shared_v22_stack
        client = server.client

        # /livez is DB-free and always 200; /readyz probes shared SQLite readiness.
        live = client.get("/livez")
        assert live.status_code == 200 and live.json()["status"] == "ok"
        ready = client.get("/readyz")
        assert ready.status_code == 200 and ready.json()["status"] == "ok"

        # Public-client RFC 7009 /oauth/revoke without client_id succeeds cleanly (200).
        rev = client.post("/oauth/revoke", data={"token": "nonexistent-public-token"})
        assert rev.status_code == 200

        # Execute a command producing distinct output and verify plaintext persistence + tail cleanup in SQLite.
        output_marker = "plain-log-marker-" + uuid.uuid4().hex
        exec_started = server.mcp(
            "exec",
            {
                "project": "codepier",
                "command": f"printf '{output_marker}'",
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        op_id = exec_started["operation_id"]
        server.finish(exec_started)
        op_view = server.must(server.client.get(f"/api/operations/{op_id}"))
        assert output_marker in op_view["output"]

        import sqlite3

        db_file = next(
            p
            for p in sorted(server.hubdir.iterdir())
            if p.is_file() and p.read_bytes()[:16] == b"SQLite format 3\x00"
        )
        conn = sqlite3.connect(str(db_file))
        try:
            op_cols = {r[1] for r in conn.execute("PRAGMA table_info(operations)")}
            assert "sealed_output" not in op_cols
            row = conn.execute(
                "SELECT output, terminal_output_chars FROM operations WHERE id=?", (op_id,)
            ).fetchone()
            assert row is not None
            plain_col, chars_col = row
            assert plain_col == output_marker
            assert chars_col == len(output_marker)
            tail_row = conn.execute(
                "SELECT id FROM operation_output_tails WHERE id=?", (op_id,)
            ).fetchone()
            assert tail_row is None
        finally:
            conn.close()

        assert ("operations", "sealed_output") not in keyring.CIPHER_COLUMNS
        assert ("operation_output_tails", "sealed_output") not in keyring.CIPHER_COLUMNS


# ---------------------------------------------------------------------------
# Track 2: Priority WebSocket Framing, Memory Relief, Queue Bypass & NAS Fixes
# ---------------------------------------------------------------------------


def test_track2_priority_send_lock_control_over_bulk():
    assert is_bulk({"type": "native_sync", "text": "x"}) is True
    assert is_bulk({"type": "artifact_chunk", "result": {}}) is True
    assert is_bulk({"type": "heartbeat"}) is False
    assert is_bulk({"type": "result", "id": "1"}) is False

    async def scenario():
        lock = PrioritySendLock()
        order: list[str] = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def initial_holder():
            async with lock.hold(bulk=True):
                started.set()
                await release.wait()
                order.append("initial")

        async def worker(label: str, bulk: bool):
            async with lock.hold(bulk=bulk):
                order.append(label)

        holder = asyncio.create_task(initial_holder())
        await started.wait()
        tasks = [
            asyncio.create_task(worker("bulk-1", True)),
            asyncio.create_task(worker("bulk-2", True)),
            *[asyncio.create_task(worker(f"ctrl-{i}", False)) for i in range(1, 10)],
        ]
        await asyncio.sleep(0.02)
        release.set()
        await asyncio.gather(holder, *tasks)
        # First 8 control frames overtake bulk-1, then anti-starvation lets bulk-1 run before ctrl-9!
        assert order[:10] == ["initial", *[f"ctrl-{i}" for i in range(1, 9)], "bulk-1"]
        assert "ctrl-9" in order and "bulk-2" in order

    asyncio.run(scenario())


def test_track2_memory_relief_and_arena_configuration(monkeypatch):
    monkeypatch.delenv("MALLOC_ARENA_MAX", raising=False)
    assert isinstance(configure(), bool)

    now = [100.0]
    trimmed: list[int] = []
    relief = MemoryRelief(
        trimmer=lambda: (trimmed.append(1) or 4096),
        clock=lambda: now[0],
    )
    healthy = MemorySample(memory_available=800 * 1024**2, memory_total=1024 * 1024**2)
    pressured = MemorySample(memory_available=80 * 1024**2, memory_total=1024 * 1024**2)
    assert relief.observe(healthy, idle=False) is None
    # Idle performs first periodic trim
    assert relief.observe(healthy, idle=True) == 4096
    assert len(trimmed) == 1
    # Cooldown (30s pressure interval) blocks immediate re-trim
    assert relief.observe(pressured, idle=False) is None
    now[0] += 35.0
    assert relief.observe(pressured, idle=False) == 4096
    assert len(trimmed) == 2
    if sys.platform.startswith("linux"):
        live_sample = sample_memory()
        assert live_sample is not None and (live_sample.memory_total or 0) > 0


def test_track2_resource_queue_strict_short_read_bypass_and_write_safety():
    async def scenario():
        clock = [10.0]
        queue = ResourceQueue(clock=lambda: clock[0], bypass_seconds=5.0)
        order: list[str] = []
        long_entered = asyncio.Event()
        release_long = asyncio.Event()

        root_proc = (Claim("agent", "path", "/repo", True, "process"),)
        sub_read = (Claim("agent", "path", "/repo/a.py", False, "file"),)
        sub_write = (Claim("agent", "path", "/repo/b.py", True, "file"),)
        sub_b_read = (Claim("agent", "path", "/repo/b.py", False, "file"),)

        async def long_cmd():
            async with queue.slot("long-proc", root_proc, lambda _: None):
                long_entered.set()
                await release_long.wait()
                order.append("long-proc-done")

        # 1. Non-conflicting active long process + queued conflicting process + short file read:
        # Hold `/repo/other` as a >5s active process, queue a whole-repo process behind it,
        # and verify a short file read on `/repo/a.py` overtakes the queued whole-repo process!
        other_proc = (Claim("agent", "path", "/repo/other", True, "process"),)
        p1_entered = asyncio.Event()
        p1_release = asyncio.Event()

        async def active_other():
            async with queue.slot("p1", other_proc, lambda _: None):
                p1_entered.set()
                await p1_release.wait()
                order.append("p1-done")

        async def queued_whole_repo_proc():
            async with queue.slot("p2", root_proc, lambda _: None):
                order.append("p2-done")

        async def short_file_read():
            async with queue.slot("read-a", sub_read, lambda _: None):
                order.append("read-a-done")

        t1 = asyncio.create_task(active_other())
        await p1_entered.wait()
        t2 = asyncio.create_task(queued_whole_repo_proc())
        await asyncio.sleep(0.02)
        # Advance clock past 5.0s bypass window!
        clock[0] += 6.0
        t3 = asyncio.create_task(short_file_read())
        await asyncio.wait_for(t3, timeout=1.0)
        assert order == ["read-a-done"]
        p1_release.set()
        await asyncio.gather(t1, t2)
        assert order == ["read-a-done", "p1-done", "p2-done"]

        # 2. Read-your-writes invariant: a short read MUST NOT overtake a queued file edit/write!
        order.clear()
        t_long = asyncio.create_task(long_cmd())
        await long_entered.wait()
        clock[0] += 10.0
        t_write = asyncio.create_task(
            (lambda: _enter_and_record(queue, "file-write", sub_write, order))()
        )
        await asyncio.sleep(0.02)
        t_read_after_write = asyncio.create_task(
            (lambda: _enter_and_record(queue, "read-after-write", sub_b_read, order))()
        )
        await asyncio.sleep(0.05)
        assert order == []
        release_long.set()
        await asyncio.gather(t_long, t_write, t_read_after_write)
        assert order == ["long-proc-done", "file-write", "read-after-write"]

    async def _enter_and_record(queue, name, claims, order):
        async with queue.slot(name, claims, lambda _: None):
            order.append(name)

    asyncio.run(scenario())


def test_track2_smb_atomic_publish_and_git_freshness_timeout(tmp_path, monkeypatch):
    import errno

    staging = tmp_path / ".stage-1"
    staging.write_bytes(b"atomic-nas-content")
    dest = tmp_path / "published.txt"

    # Simulate SMB/CIFS share rejecting hardlinks with EOPNOTSUPP
    monkeypatch.setattr(os, "link", lambda *_a, **_kw: (_ for _ in ()).throw(OSError(errno.EOPNOTSUPP, "no hardlinks")))
    pub = publish_new_file(staging, dest)
    assert dest.read_bytes() == b"atomic-nas-content"
    assert pub.source_retained is False

    # Exclusive publication MUST refuse to clobber an existing file
    staging2 = tmp_path / ".stage-2"
    staging2.write_bytes(b"clobber-attempt")
    with pytest.raises(FileExistsError):
        publish_new_file(staging2, dest)
    assert dest.read_bytes() == b"atomic-nas-content"

    # Git freshness separates `.git` metadata from a slow NAS worktree status timeout
    import subprocess as sp
    repo = tmp_path / "slow-nas-repo"
    repo.mkdir()
    sp.run(["git", "init", str(repo)], check=True, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    orig_run = sp.run

    def slow_status_only(cmd, *a, **kw):
        if isinstance(cmd, list) and "status" in cmd:
            raise sp.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout", 0.1))
        return orig_run(cmd, *a, **kw)

    monkeypatch.setattr(sp, "run", slow_status_only)
    fresh = gf_mod.freshness(repo)
    assert isinstance(fresh, dict) and fresh.get("available") is True
    assert fresh.get("status_reason") == "git_status_timeout" and fresh.get("dirty") is None


# ---------------------------------------------------------------------------
# Track 3: Unified `query`/`act`, `output_offset`, Batch Read, `.gitignore` Tree & Knowledge Map
# ---------------------------------------------------------------------------


def test_track3_unified_catalog_token_savings_and_end_to_end_features(shared_v22_stack):
    if True:
        server = shared_v22_stack
        headers = {
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + server.pat,
        }

        # 1. Default `/mcp` preserves exact v2.1 NATIVE_CATALOG (18 tools)
        default_resp = server.client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert default_resp.status_code == 200
        default_tools = default_resp.json()["result"]["tools"]
        assert {t["name"] for t in default_tools} == NATIVE_CATALOG
        default_bytes = len(json.dumps(default_tools, separators=(",", ":")).encode("utf-8"))

        # 2. Profile with `builtin_tools='compact'` + `tool_descriptions='short'` on `/mcp` exposes [act, get_profile, query] with >78% token savings!
        compact_prof = server.must(
            server.client.post(
                "/api/spaces/alice/profiles",
                json={
                    "label": "Compact Short Profile",
                    "builtin_tools": "compact",
                    "tool_descriptions": "short",
                    "policy": server.profile_policy,
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )
        compact_conn = server.must(
            server.client.post(
                "/api/spaces/alice/connections",
                json={
                    "name": "Compact Short Conn",
                    "profile_id": compact_prof["id"],
                    "profile_version": compact_prof["version"],
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )
        unified_resp = server.client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer " + compact_conn["token"],
            },
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )
        assert unified_resp.status_code == 200
        unified_tools = unified_resp.json()["result"]["tools"]
        assert [t["name"] for t in unified_tools] == ["act", "get_profile", "query"]
        unified_bytes = len(json.dumps(unified_tools, separators=(",", ":")).encode("utf-8"))
        reduction = 1.0 - (unified_bytes / default_bytes)
        assert reduction >= 0.78, f"Expected >=78% schema reduction, got {reduction:.1%}"

        # 3. `.gitignore`-aware tree + batch multi-file read + unified `query`/`act` execution
        (server.project_root / ".gitignore").write_text("ignored_build/\n*.secret.log\n", encoding="utf-8")
        (server.project_root / "ignored_build").mkdir()
        (server.project_root / "ignored_build/bundle.js").write_text("console.log(1)\n", encoding="utf-8")
        (server.project_root / "app.secret.log").write_text("noise\n", encoding="utf-8")
        (server.project_root / "pkg").mkdir()
        (server.project_root / "pkg/__init__.py").write_text("", encoding="utf-8")
        (server.project_root / "pkg/helper.py").write_text("def compute_magic():\n    return 42\n", encoding="utf-8")
        (server.project_root / "pkg/service.py").write_text(
            "from pkg.helper import compute_magic\n\nclass EngineService:\n    pass\n",
            encoding="utf-8",
        )

        tree_filtered = server.mcp(
            "query", {"action": "tree", "project": "codepier", "args": {"depth": 3}}
        )
        paths_filtered = {e["path"] for e in tree_filtered["entries"]}
        assert "pkg/service.py" in paths_filtered
        assert "ignored_build" not in paths_filtered
        assert "app.secret.log" not in paths_filtered

        tree_all = server.mcp(
            "query",
            {
                "action": "tree",
                "project": "codepier",
                "args": {"depth": 3, "include_ignored": True},
            },
        )
        paths_all = {e["path"] for e in tree_all["entries"]}
        assert "ignored_build" in paths_all and "app.secret.log" in paths_all

        # Batch multi-file read via `query(action='file', view='batch')`
        batch = server.mcp(
            "query",
            {
                "action": "file",
                "project": "codepier",
                "args": {
                    "items": [
                        {"path": "pkg/helper.py", "offset": 1, "limit": 10},
                        {"path": "pkg/service.py", "offset": 1, "limit": 10},
                    ]
                },
            },
        )
        assert len(batch["files"]) == 2
        assert all(item["ok"] for item in batch["files"])
        assert "compute_magic" in batch["files"][0]["content"]

        # 4. SHA-256-bound Project Knowledge Map build, query, and automatic staleness withholding
        built = server.mcp(
            "act",
            {
                "action": "knowledge",
                "project": "codepier",
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        if built.get("pending"):
            built = server.finish(built)
        assert built["state"] == "ready" and built["entries_count"] >= 3

        queried = server.mcp(
            "query",
            {
                "action": "knowledge",
                "project": "codepier",
                "args": {"query": "EngineService"},
            },
        )
        assert queried["state"] == "ready"
        svc_entry = next(e for e in queried["entries"] if e["path"] == "pkg/service.py")
        assert svc_entry["state"] == "current"
        assert "EngineService" in svc_entry["symbols"]
        assert "pkg/helper.py" in svc_entry["related_paths"]

        # Mutate `pkg/service.py` on disk and verify knowledge query flags `state='stale'` & withholds old summary!
        (server.project_root / "pkg/service.py").write_text(
            "class ReplacedService:\n    pass\n", encoding="utf-8"
        )
        stale_check = server.mcp(
            "query",
            {
                "action": "knowledge",
                "project": "codepier",
                "args": {"paths": ["pkg/service.py"]},
            },
        )
        stale_entry = next(e for e in stale_check["entries"] if e["path"] == "pkg/service.py")
        assert stale_entry["state"] == "stale"
        assert "summary" not in stale_entry
        assert stale_check["refresh_required"] is True

        # 5. `output_offset` character-range log continuation with full SHA-256 verification
        full_log = "".join(f"LINE-{idx:04d}-PAYLOAD\n" for idx in range(120))
        (server.project_root / "sample_output.log").write_text(full_log, encoding="utf-8")
        expected_sha = digest(full_log.encode("utf-8"))
        cmd_started = server.mcp(
            "act",
            {
                "action": "exec",
                "project": "codepier",
                "command": "cat sample_output.log",
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        op_id = cmd_started["operation_id"]
        server.finish(cmd_started)
        assembled = []
        cursor_offset = 0
        while True:
            page = server.mcp(
                "task_query",
                {
                    "operation": "get",
                    "operation_ids": [op_id],
                    "output_offset": cursor_offset,
                    "output_limit": 500,
                },
            )["operations"][0]
            assert page["output_original_sha256"] == expected_sha
            assembled.append(page["output"])
            nxt = page.get("output_next")
            if not nxt:
                break
            cursor_offset = nxt["output_offset"]
        assert "".join(assembled) == full_log


# ---------------------------------------------------------------------------
# Track 4: Runner OpenSSH Web SSH (`tmux`) & SFTP SHA-256 Artifact Staging
# ---------------------------------------------------------------------------


def test_track4_sftp_stage_state_machine_and_tmux_probe_parsers():
    # UTF-8 scrollback boundary safety
    sample = ("你好世界-tmux-scrollback\n" * 8).encode("utf-8")
    trimmed = trim_utf8_scrollback(sample, 25)
    assert len(trimmed) <= 25
    trimmed.decode("utf-8")  # Never splits multi-byte UTF-8 sequences!

    # Trusted tmux probe parsing
    ok = parse_tmux_probe(0, b"/usr/bin/tmux\ntmux 3.4\n")
    assert ok == {"available": True, "binary": "/usr/bin/tmux", "version": "3.4", "reason": None}
    missing = parse_tmux_probe(127, b"")
    assert missing["available"] is False and missing["reason"] == "TMUX_NOT_INSTALLED"
    untrusted = parse_tmux_probe(78, b"")
    assert untrusted["available"] is False and untrusted["reason"] == "TMUX_LOCATION_UNSUPPORTED"
    with pytest.raises( Exception ):
        parse_tmux_probe(0, b"/tmp/evil/tmux\ntmux 3.4\n")

    ref = TmuxReference.for_session("a" * 32)
    assert ref.socket == "codepier_" + "a" * 32 and ref.session == "cp_" + "a" * 32

    # In-memory SFTP StageSession verification & rollback on digest mismatch
    @dataclass
    class FakeAttrs:
        permissions: int
        size: int = 0
        uid: int = 0

    class FakeSFTP:
        def __init__(self, corrupt_readback: bool = False):
            self.corrupt_readback = corrupt_readback
            self.files: dict[str, bytearray] = {}
            self.modes: dict[str, int] = {"/tmp": stat.S_IFDIR | stat.S_ISVTX | 0o777}
            self.uids: dict[str, int] = {"/tmp": 0}

        async def lstat(self, path: str):
            if path not in self.modes:
                raise FileNotFoundError(path)
            size = len(self.files.get(path, b""))
            return FakeAttrs(self.modes[path], size=size, uid=self.uids.get(path, 1000))

        async def mkdir(self, path: str, attrs):
            self.modes[path] = stat.S_IFDIR | (attrs.permissions or 0o700)

        def open(self, path: str, mode: str, attrs=None):
            sftp = self

            class _Handle:
                def __init__(self):
                    self.pos = 0

                async def __aenter__(self):
                    if "x" in mode:
                        if path in sftp.files:
                            raise FileExistsError(path)
                        sftp.files[path] = bytearray()
                        sftp.modes[path] = stat.S_IFREG | (attrs.permissions or 0o600)
                    return self

                async def __aexit__(self, *_exc):
                    return False

                async def write(self, data: bytes):
                    sftp.files[path].extend(data)

                async def read(self, n: int) -> bytes:
                    raw = bytes(sftp.files[path][self.pos : self.pos + n])
                    self.pos += len(raw)
                    if raw and sftp.corrupt_readback:
                        return b"X" * len(raw)
                    return raw

            return _Handle()

        async def rename(self, src: str, dst: str):
            self.files[dst] = self.files.pop(src)
            self.modes[dst] = self.modes.pop(src)

        async def remove(self, path: str):
            self.files.pop(path, None)
            self.modes.pop(path, None)

        async def rmdir(self, path: str):
            self.modes.pop(path, None)

    payload = b"release-tarball-payload-v2.2"
    art = StageArtifact("b" * 32, hashlib.sha256(payload).hexdigest(), len(payload))

    async def chunks():
        yield payload[:10]
        yield payload[10:]

    good_sftp = FakeSFTP()
    res = asyncio.run(stage_artifact(good_sftp, art, chunks(), lambda: None, budget_seconds=10.0))
    assert res["verified_remote_sha256"] is True
    assert bytes(good_sftp.files[res["staged_path"]]) == payload

    bad_sftp = FakeSFTP(corrupt_readback=True)
    with pytest.raises(Exception) as exc_info:
        asyncio.run(stage_artifact(bad_sftp, art, chunks(), lambda: None, budget_seconds=10.0))
    assert getattr(exc_info.value, "code", "") == "VPS_STAGE_DIGEST_MISMATCH"
    assert bad_sftp.files == {}  # Incomplete upload was cleaned up before commit!


def test_track4_end_to_end_runner_openssh_sftp_staging_and_tmux_terminal(shared_v22_stack, tmp_path):
    if True:
        server = shared_v22_stack
        vps_id = "a" * 32
        target = f"vps:{vps_id}"
        remote_fs = tmp_path / "fake-remote-vps"
        remote_fs.mkdir()
        tmux_state_dir = remote_fs / "tmux-sockets"
        tmux_state_dir.mkdir()

        # Install deterministic local fake `sftp` and fake `ssh` (with tmux support) in `server.bin`
        fake_sftp = server.bin / "sftp"
        fake_sftp.write_text(
            "#!" + sys.executable + "\n"
            "import os, shlex, shutil, sys\n"
            "from pathlib import Path\n"
            f"ROOT = Path({str(remote_fs)!r})\n"
            "if '--' not in sys.argv or sys.argv[sys.argv.index('--') + 1] != 'fixture':\n"
            "    raise SystemExit(255)\n"
            "def map_remote(p):\n"
            "    assert p.startswith('/tmp/'), p\n"
            "    out = ROOT / p.lstrip('/')\n"
            "    out.parent.mkdir(parents=True, exist_ok=True)\n"
            "    return out\n"
            "for raw in sys.stdin.read().splitlines():\n"
            "    line = raw.strip()\n"
            "    if not line:\n"
            "        continue\n"
            "    ignore = line.startswith('-')\n"
            "    if ignore:\n"
            "        line = line[1:].strip()\n"
            "    parts = shlex.split(line)\n"
            "    op = parts[0]\n"
            "    try:\n"
            "        if op == 'mkdir':\n"
            "            map_remote(parts[1]).mkdir(exist_ok=False)\n"
            "        elif op == 'chmod':\n"
            "            os.chmod(map_remote(parts[2]), int(parts[1], 8))\n"
            "        elif op == 'put':\n"
            "            shutil.copyfile(parts[1], map_remote(parts[2]))\n"
            "        elif op == 'get':\n"
            "            shutil.copyfile(map_remote(parts[1]), parts[2])\n"
            "        elif op == 'rename':\n"
            "            src, dst = map_remote(parts[1]), map_remote(parts[2])\n"
            "            if dst.exists():\n"
            "                raise FileExistsError(dst)\n"
            "            src.rename(dst)\n"
            "        elif op == 'rm':\n"
            "            map_remote(parts[1]).unlink()\n"
            "        elif op == 'rmdir':\n"
            "            map_remote(parts[1]).rmdir()\n"
            "        else:\n"
            "            raise RuntimeError('unknown sftp op ' + op)\n"
            "    except Exception:\n"
            "        if not ignore:\n"
            "            raise SystemExit(1)\n",
            encoding="utf-8",
        )
        fake_sftp.chmod(0o700)

        # Fake `ssh` handles `_PROBE_SCRIPT`, `tmux -u -L <sock> ...` session persistence, and normal shell commands!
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
            "        sfile.write_text('TMUX-RESTORED-SCROLLBACK\\n', encoding='utf-8')\n"
            "        raise SystemExit(0)\n"
            "    if rest.startswith('capture-pane'):\n"
            "        sys.stdout.write(sfile.read_text(encoding='utf-8') if sfile.exists() else '')\n"
            "        raise SystemExit(0)\n"
            "    if rest.startswith('kill-session'):\n"
            "        sfile.unlink(missing_ok=True)\n"
            "        raise SystemExit(0)\n"
            "    if rest.startswith('attach-session'):\n"
            "        os.execv('/bin/sh', ['sh', '-i'])\n"
            "os.execv('/bin/sh', ['sh', '-c', cmd])\n",
            encoding="utf-8",
        )
        fake_ssh.chmod(0o700)

        # 1. Register an immutable release artifact in project `codepier`, then stage it to `vps:a*32` over OpenSSH SFTP!
        release_bytes = b"codepier-v2.2.0-release-bundle\n" * 64
        expected_sha = hashlib.sha256(release_bytes).hexdigest()
        (server.project_root / "release.bundle").write_bytes(release_bytes)

        reg = server.mcp(
            "act",
            {
                "action": "artifact",
                "project": "codepier",
                "path": "release.bundle",
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        if reg.get("pending"):
            reg = server.finish(reg)
        artifact_id = reg["artifact_id"]
        assert reg["sha256"] == expected_sha

        # Verify a connection WITHOUT whole-VPS `execute` permission cannot stage to the VPS!
        no_vps_profile = server.must(
            server.client.post(
                "/api/spaces/alice/profiles",
                json={
                    "label": "Project only no VPS",
                    "policy": {
                        "project_rules": [{"projects": ["project"], "actions": ["read", "write", "execute"]}]
                    },
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )
        no_vps_conn = server.must(
            server.client.post(
                "/api/spaces/alice/connections",
                json={
                    "name": "No VPS conn",
                    "profile_id": no_vps_profile["id"],
                    "profile_version": no_vps_profile["version"],
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )
        no_vps_reg = server.mcp(
            "act",
            {
                "action": "artifact",
                "project": "codepier",
                "path": "release.bundle",
                "idempotency_key": uuid.uuid4().hex,
            },
            token=no_vps_conn["token"],
        )
        if no_vps_reg.get("pending"):
            no_vps_reg = server.finish(no_vps_reg)
        denied = server.mcp(
            "act",
            {
                "action": "vps_stage",
                "project": "codepier",
                "target": target,
                "args": {"artifact_id": no_vps_reg["artifact_id"]},
                "idempotency_key": uuid.uuid4().hex,
            },
            token=no_vps_conn["token"],
            expect_error=True,
        )
        assert denied["error"]["code"] == "VPS_NOT_FOUND"

        # Authorized connection stages artifact over Runner OpenSSH SFTP with readback SHA-256 verification!
        staged = server.mcp(
            "act",
            {
                "action": "vps_stage",
                "project": "codepier",
                "target": target,
                "args": {"artifact_id": artifact_id},
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        if staged.get("pending"):
            staged = server.finish(staged)
        assert staged["verified_remote_sha256"] is True
        assert staged["sha256"] == expected_sha
        landed = remote_fs / staged["staged_path"].lstrip("/")
        assert landed.read_bytes() == release_bytes
        assert stat.S_IMODE(landed.stat().st_mode) == 0o600
        assert stat.S_IMODE(landed.parent.stat().st_mode) == 0o700

        # 2. Panel & MCP Web SSH `tmux` capability probe and persistent `tmux` PTY session lifecycle!
        checked = server.must(
            server.client.post(f"/api/spaces/alice/vps/{vps_id}/terminal/check", json={})
        )
        assert checked["tmux"]["available"] is True
        assert checked["tmux"]["binary"] == "/usr/bin/tmux"
        assert checked["tmux"]["version"] == "3.4"

        opened = server.must(
            server.client.post(
                f"/api/spaces/alice/vps/{vps_id}/terminal/sessions",
                json={"persistence": "tmux", "rows": 30, "cols": 100, "idempotency_key": uuid.uuid4().hex},
            )
        )
        sid = opened["session_id"]
        assert opened["persistence"] == "tmux"
        tmux_meta = opened["tmux"]
        assert tmux_meta["socket"] == f"codepier_{sid}"
        sock_file = tmux_state_dir / f"codepier_{sid}.log"
        assert sock_file.exists()

        # Reattach to the existing remote `tmux` session using `tmux_session_id` and confirm scrollback recovery!
        recovered = server.must(
            server.client.post(
                f"/api/spaces/alice/vps/{vps_id}/terminal/sessions",
                json={
                    "persistence": "tmux",
                    "tmux_session_id": sid,
                    "rows": 30,
                    "cols": 100,
                    "idempotency_key": uuid.uuid4().hex,
                },
            )
        )
        rec_sid = recovered["session_id"]
        read_back = server.must(
            server.client.post(
                "/api/tools/call",
                json={"tool": "session", "arguments": {"operation": "read", "session_id": rec_sid, "cursor": 0}},
            )
        )
        if read_back.get("pending"):
            read_back = server.finish(read_back)
        elif isinstance(read_back.get("result"), dict):
            read_back = read_back["result"].get("data") or read_back
        assert "TMUX-RESTORED-SCROLLBACK" in read_back["data"]

        # Explicit terminal close terminates the remote `tmux` session cleanly!
        closed = server.must(
            server.client.post(f"/api/vps-terminal/sessions/{rec_sid}/close", json={})
        )
        assert closed["state"] == "closed"
        assert not sock_file.exists()
        server.client.post(f"/api/vps-terminal/sessions/{sid}/close", json={})
