"""Stage one immutable artifact via Runner-owned OpenSSH SFTP without invoking a remote shell.

Preserves CodePier v2.1's zero-password Runner VPS inventory boundary: credentials,
IdentityFile, ProxyJump and known_hosts belong strictly to the Runner's local OpenSSH.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import contextlib
from dataclasses import dataclass
from typing import Any
import hashlib
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import tempfile
import time

from agent.ssh import target_config
from shared.execution_policy import enforce_argv
from shared.util import DevError

STAGE_ROOT = "/tmp"
CHUNK_LIMIT = 256 * 1024
MAX_STAGE_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class StageArtifact:
    artifact_id: str
    sha256: str
    size: int

    def __post_init__(self):
        if not re.fullmatch(r"[0-9a-f]{32}", self.artifact_id):
            raise ValueError("Invalid artifact identifier")
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("Invalid artifact digest")
        if type(self.size) is not int or not 0 < self.size <= MAX_STAGE_BYTES:
            raise ValueError("Invalid artifact size")


def _require_mode(attrs, directory: bool, mode: int):
    bits = getattr(attrs, "permissions", None)
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not isinstance(bits, int) or not kind(bits) or stat.S_IMODE(bits) != mode:
        raise DevError("VPS_STAGE_UNSAFE_MODE", "远端文件类型或权限无法验证，未继续传包", 409)


def _digest_failure():
    return DevError(
        "VPS_STAGE_DIGEST_MISMATCH", "远端或本地产物大小／SHA-256 不匹配，未确认传包", 409
    )


@dataclass
class _SimpleAttrs:
    permissions: int | None = None
    size: int | None = None
    uid: int | None = None


@dataclass
class StageSession:
    sftp: Any
    artifact: StageArtifact
    ensure_authorized: Callable[[], None]
    attrs_factory: Callable
    directory: str
    directory_created: bool = False
    file_created: bool = False
    commit_attempted: bool = False

    @property
    def incomplete(self) -> str:
        return self.directory + "/artifact.part"

    @property
    def complete(self) -> str:
        return self.directory + "/artifact.bin"

    async def write(self, chunks: AsyncIterator[bytes]):
        self.ensure_authorized()
        parent = await self.sftp.lstat(STAGE_ROOT)
        bits = parent.permissions
        if (
            parent.uid != 0
            or not isinstance(bits, int)
            or not stat.S_ISDIR(bits)
            or not (bits & stat.S_ISVTX)
        ):
            raise DevError("VPS_STAGE_UNSAFE_ROOT", "VPS 缺少安全的临时目录，未开始传包", 409)
        self.ensure_authorized()
        await self.sftp.mkdir(self.directory, self.attrs_factory(permissions=0o700))
        self.directory_created = True
        _require_mode(await self.sftp.lstat(self.directory), True, 0o700)
        self.ensure_authorized()
        async with self.sftp.open(
            self.incomplete, "xb", self.attrs_factory(permissions=0o600)
        ) as remote:
            self.file_created = True
            _require_mode(await self.sftp.lstat(self.incomplete), False, 0o600)
            await self._copy(chunks, remote)

    async def _copy(self, chunks: AsyncIterator[bytes], remote):
        digest = hashlib.sha256()
        count = 0
        async for chunk in chunks:
            self.ensure_authorized()
            if not isinstance(chunk, bytes) or not 0 < len(chunk) <= CHUNK_LIMIT:
                raise DevError("VPS_STAGE_BAD_CHUNK", "构建产物返回了无效数据块", 409)
            count += len(chunk)
            if count > self.artifact.size:
                raise _digest_failure()
            digest.update(chunk)
            await remote.write(chunk)
        self._verify_digest(count, digest)

    async def verify(self):
        self.ensure_authorized()
        attrs = await self.sftp.lstat(self.incomplete)
        _require_mode(attrs, False, 0o600)
        if attrs.size != self.artifact.size:
            raise _digest_failure()
        count, digest = 0, hashlib.sha256()
        async with self.sftp.open(self.incomplete, "rb") as remote:
            while True:
                self.ensure_authorized()
                block = await remote.read(CHUNK_LIMIT)
                if not block:
                    break
                count += len(block)
                if count > self.artifact.size:
                    raise _digest_failure()
                digest.update(block)
        self._verify_digest(count, digest)

    def _verify_digest(self, count: int, digest):
        if count != self.artifact.size or digest.hexdigest() != self.artifact.sha256:
            raise _digest_failure()

    async def remove_incomplete(self):
        if self.commit_attempted or not self.directory_created:
            return
        with contextlib.suppress(Exception):
            if self.file_created:
                await self.sftp.remove(self.incomplete)
        with contextlib.suppress(Exception):
            await self.sftp.rmdir(self.directory)


async def stage_artifact(
    sftp,
    artifact: StageArtifact,
    chunks: AsyncIterator[bytes],
    ensure_authorized: Callable[[], None],
    *,
    budget_seconds: float,
    attrs_factory=None,
    record: Callable[[str], None] = lambda _stage: None,
) -> dict:
    """Stage via an async SFTP client with readback SHA-256 verification before atomic rename."""
    factory = attrs_factory or (lambda **kwargs: _SimpleAttrs(**kwargs))
    directory = f"{STAGE_ROOT}/.codepier-stage-{secrets.token_hex(16)}"
    session = StageSession(sftp, artifact, ensure_authorized, factory, directory)
    try:
        async with asyncio.timeout(max(1.0, float(budget_seconds))):
            record("vps_artifact_upload")
            await session.write(chunks)
            record("vps_artifact_verify")
            await session.verify()
            ensure_authorized()
            record("vps_artifact_commit")
            session.commit_attempted = True
            await sftp.rename(session.incomplete, session.complete)
            final = await sftp.lstat(session.complete)
            _require_mode(final, False, 0o600)
            if final.size != artifact.size:
                raise _digest_failure()
            return {
                "artifact_id": artifact.artifact_id,
                "sha256": artifact.sha256,
                "bytes": artifact.size,
                "directory": session.directory,
                "staged_path": session.complete,
                "verified_remote_sha256": True,
            }
    except BaseException:
        await session.remove_incomplete()
        raise


def sftp_argv(config: dict, project: dict) -> list[str]:
    target = target_config(config, project)
    environment = config.get("shell", {}).get("env", {})
    sftp_bin = shutil.which("sftp", path=environment.get("PATH", os.environ.get("PATH", os.defpath)))
    if not sftp_bin:
        raise DevError("SSH_DEPENDENCY_MISSING", "System OpenSSH sftp is not installed on this Runner", 409)
    strict = "yes" if target["host_key_policy"] == "strict" else "accept-new"
    argv = [
        sftp_bin,
        "-b",
        "-",
        "-o",
        "BatchMode=yes",
        "-o",
        f"StrictHostKeyChecking={strict}",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
    ]
    if target["config_file"]:
        if not Path(target["config_file"]).is_file():
            raise DevError(
                "SSH_CONFIG_UNAVAILABLE",
                "The configured Runner-local SSH configuration is unavailable",
                409,
            )
        argv += ["-F", target["config_file"]]
    return argv + ["--", target["host_alias"]]


def _sftp_quote(path: str) -> str:
    if any(ch in path for ch in ("\x00", "\n", "\r", '"', "\\")):
        raise DevError("INVALID_STAGE_PATH", "SFTP 路径包含不允许的控制字符", 400)
    return f'"{path}"'


def _verify_local_snapshot(agent, record: dict) -> tuple[Path, StageArtifact]:
    artifact = StageArtifact(record["artifact_id"], record["sha256"], int(record["bytes"]))
    with agent.artifacts.lock, agent.journal.lock:
        row = agent.journal.db.execute(
            "SELECT * FROM artifact_snapshots WHERE id=?", (artifact.artifact_id,)
        ).fetchone()
    if not row:
        raise DevError("ARTIFACT_NOT_FOUND", "当前 Runner 未找到已登记的产物快照", 404)
    if row["expires"] <= time.time():
        raise DevError("ARTIFACT_EXPIRED", "产物快照已过期，请重新登记", 410)
    if row["sha256"] != artifact.sha256 or int(row["bytes"]) != artifact.size:
        raise _digest_failure()
    snapshot = agent.artifacts.directory / (artifact.artifact_id + ".bin")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(snapshot, flags)
    except OSError as exc:
        raise DevError("ARTIFACT_UNREADABLE", "无法打开本地产物快照", 409) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size != artifact.size:
            raise DevError("ARTIFACT_CORRUPT", "本地产物快照不完整", 409)
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, CHUNK_LIMIT)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
        if total != artifact.size or digest.hexdigest() != artifact.sha256:
            raise _digest_failure()
    finally:
        os.close(fd)
    return snapshot, artifact


async def _run_sftp_batch(
    agent,
    project: dict,
    argv: list[str],
    commands: list[str],
    *,
    timeout: float,
) -> tuple[int, str]:
    if timeout <= 0:
        raise DevError("VPS_STAGE_TIMEOUT", "VPS SFTP 传包超时，未确认可供安装的文件", 504)
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"PATH", "HOME", "USER", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "SSH_AUTH_SOCK"}
    }
    env.update(agent.config.get("shell", {}).get("env", {}))
    enforce_argv(agent.config, project, argv, agent.state_dir, env)
    payload = ("\n".join(commands) + "\n").encode("utf-8")
    extra = (
        {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=agent.state_dir,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        **extra,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(payload), timeout=max(0.05, timeout))
    except TimeoutError as exc:
        await agent.kill_process(proc, include_finished=True)
        raise DevError("VPS_STAGE_TIMEOUT", "VPS SFTP 传包超时，未确认可供安装的文件", 504) from exc
    except asyncio.CancelledError:
        await agent.kill_process(proc, include_finished=True)
        raise
    return int(proc.returncode if proc.returncode is not None else 255), stdout.decode(
        "utf-8", errors="replace"
    )[-4000:]


def _check_cancelled(agent, operation_id: str):
    if (
        operation_id in agent.cancelled
        or agent.stop_event.is_set()
        or agent.journal.is_cancelled(operation_id)
    ):
        raise DevError("CANCELLED", "传包已取消，未发布远端文件", 409)


async def execute_stage(agent, operation_id: str, project: dict, args: dict) -> dict:
    """Stage a verified local artifact onto a saved Runner OpenSSH VPS via batch SFTP."""
    record = project.get("_stage_artifact")
    if (
        not isinstance(record, dict)
        or record.get("artifact_id") != args.get("artifact_id")
        or not project.get("_vps_context")
    ):
        raise DevError("VPS_TRANSPORT_MISSING", "未收到 Hub 核验的产物与 VPS 授权信封", 403)
    if args["timeout_seconds"] > agent.config.get("ssh", {}).get("max_timeout_seconds", 86400):
        raise DevError("SSH_TIMEOUT_LIMIT", "Requested timeout exceeds the Runner SSH limit", 400)
    _check_cancelled(agent, operation_id)
    snapshot, artifact = await asyncio.to_thread(_verify_local_snapshot, agent, record)
    argv = sftp_argv(agent.config, project)
    started = time.monotonic()
    budget = float(args["timeout_seconds"])
    directory = f"{STAGE_ROOT}/.codepier-stage-{secrets.token_hex(16)}"
    incomplete = f"{directory}/artifact.part"
    complete = f"{directory}/artifact.bin"
    commit_attempted = False
    upload_attempted = False

    try:
        _check_cancelled(agent, operation_id)
        agent.phase(operation_id, "vps_artifact_upload")
        upload_cmds = [
            f"mkdir {_sftp_quote(directory)}",
            f"chmod 700 {_sftp_quote(directory)}",
            f"put {_sftp_quote(str(snapshot))} {_sftp_quote(incomplete)}",
            f"chmod 600 {_sftp_quote(incomplete)}",
        ]
        upload_attempted = True
        code, out = await _run_sftp_batch(
            agent, project, argv, upload_cmds, timeout=budget - (time.monotonic() - started)
        )
        if code != 0:
            low = out.lower()
            if "subsystem request failed" in low or "sftp-server" in low:
                raise DevError("VPS_SFTP_UNAVAILABLE", "目标没有可用 SFTP 子系统，未写入文件", 409)
            raise DevError("VPS_STAGE_SSH_FAILED", "OpenSSH SFTP 上传未完成，未发布文件", 502)

        _check_cancelled(agent, operation_id)
        agent.phase(operation_id, "vps_artifact_verify")
        fd, readback_tmp = tempfile.mkstemp(prefix=".sftp-verify-", dir=agent.state_dir)
        os.close(fd)
        os.chmod(readback_tmp, 0o600)
        try:
            code, _ = await _run_sftp_batch(
                agent,
                project,
                argv,
                [f"get {_sftp_quote(incomplete)} {_sftp_quote(readback_tmp)}"],
                timeout=budget - (time.monotonic() - started),
            )
            if code != 0:
                raise DevError("VPS_STAGE_IO_FAILED", "OpenSSH SFTP 远端回读校验失败", 502)
            verify_digest = hashlib.sha256()
            verify_size = 0
            with open(readback_tmp, "rb") as handle:
                while chunk := handle.read(CHUNK_LIMIT):
                    verify_size += len(chunk)
                    verify_digest.update(chunk)
            if verify_size != artifact.size or verify_digest.hexdigest() != artifact.sha256:
                raise _digest_failure()
        finally:
            with contextlib.suppress(OSError):
                os.unlink(readback_tmp)

        _check_cancelled(agent, operation_id)
        agent.phase(operation_id, "vps_artifact_commit")
        commit_attempted = True
        code, _ = await _run_sftp_batch(
            agent,
            project,
            argv,
            [f"rename {_sftp_quote(incomplete)} {_sftp_quote(complete)}"],
            timeout=budget - (time.monotonic() - started),
        )
        if code != 0:
            raise DevError(
                "VPS_STAGE_COMMIT_UNCERTAIN",
                "SFTP 最终原子重命名状态未确认；保留远端目录以供核查，请勿盲目重复部署",
                502,
            )
        return {
            "artifact_id": artifact.artifact_id,
            "sha256": artifact.sha256,
            "bytes": artifact.size,
            "directory": directory,
            "staged_path": complete,
            "verified_remote_sha256": True,
            "target": args["target"],
        }
    except BaseException:
        if upload_attempted and not commit_attempted:
            with contextlib.suppress(BaseException):
                await asyncio.shield(
                    _run_sftp_batch(
                        agent,
                        project,
                        argv,
                        [f"-rm {_sftp_quote(incomplete)}", f"-rmdir {_sftp_quote(directory)}"],
                        timeout=10.0,
                    )
                )
        raise
