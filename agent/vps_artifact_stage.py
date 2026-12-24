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


def _hash_file(path: str) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK_LIMIT):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()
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


def _verify_local_file(agent, project: dict, rel_path: str) -> tuple[Path, StageArtifact]:
    root, _ = agent.engine.root(project)
    resolved = agent.engine.path(root, rel_path, False)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(resolved, flags)
    except OSError as exc:
        raise DevError("FILE_UNREADABLE", "無法打開本地專案檔案進行傳送", 409) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > MAX_STAGE_BYTES:
            raise DevError("FILE_INVALID", "本地檔案無效或超出傳送大小上限", 409)
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, CHUNK_LIMIT)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
        if total != st.st_size:
            raise _digest_failure()
    finally:
        os.close(fd)
    sha = digest.hexdigest()
    return resolved, StageArtifact(sha[:32], sha, total)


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
    """Stage a verified local project file onto a saved Runner OpenSSH VPS via batch SFTP."""
    if not project.get("_vps_context"):
        raise DevError("VPS_TRANSPORT_MISSING", "未收到 Hub 核驗的 VPS 授權信封", 403)
    if args["timeout_seconds"] > agent.config.get("ssh", {}).get("max_timeout_seconds", 86400):
        raise DevError("SSH_TIMEOUT_LIMIT", "Requested timeout exceeds the Runner SSH limit", 400)
    _check_cancelled(agent, operation_id)
    snapshot, artifact = await asyncio.to_thread(_verify_local_file, agent, project, args["path"])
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
            verify_size, verify_hex = await asyncio.to_thread(_hash_file, readback_tmp)
            if verify_size != artifact.size or verify_hex != artifact.sha256:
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
            "path": args["path"],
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
