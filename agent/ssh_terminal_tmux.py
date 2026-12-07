"""Runner-owned OpenSSH tmux discovery and isolated session control for workspace VPS targets.

Uses only the Runner's approved OpenSSH alias and configuration (`agent.ssh`). No SSH
passwords, private keys, or model-selected hostnames ever cross the Hub/Runner protocol.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
import re
import shlex
import subprocess
import uuid

from agent.ssh import ssh_argv, target_config
from shared.execution_policy import enforce_argv
from shared.util import DevError

_TMUX_PATHS = ("/usr/bin/tmux", "/bin/tmux", "/usr/local/bin/tmux", "/opt/homebrew/bin/tmux")
_USER_TMUX_TOKEN = "$HOME/.local/bin/tmux"
_USER_TMUX_BINARY = '"$HOME/.local/bin/tmux"'
_USER_TMUX_CHECK = (
    'test "$(/usr/bin/uname -s)" = Darwin && test -n "${HOME:-}" '
    '&& test ! -L "$HOME/.local" && test -O "$HOME/.local" '
    '&& test ! -L "$HOME/.local/bin" && test -O "$HOME/.local/bin" '
    '&& test ! -L "$HOME/.local/bin/tmux" && test -O "$HOME/.local/bin/tmux" '
    '&& test -f "$HOME/.local/bin/tmux" && test -x "$HOME/.local/bin/tmux"'
)
_PROBE_SCRIPT = (
    "located=$(command -v tmux 2>/dev/null) || located=; "
    + 'for candidate in "$located" '
    + " ".join(shlex.quote(path) for path in _TMUX_PATHS)
    + "; do "
    + 'case "$candidate" in '
    + "|".join(_TMUX_PATHS)
    + ") ;; *) continue ;; esac; "
    + 'if test -f "$candidate" && test -x "$candidate"; then '
    + "printf '%s\\n' \"$candidate\"; exec \"$candidate\" -V; fi; done; "
    + f"if {_USER_TMUX_CHECK}; then "
    + "printf '%s\\n' "
    + shlex.quote(_USER_TMUX_TOKEN)
    + "; "
    + f"exec {_USER_TMUX_BINARY} -V; fi; "
    + 'test -z "$located" || exit 78; exit 127'
)


def _drop_incomplete_utf8_tail(data: bytes) -> bytes:
    for back in range(1, min(4, len(data)) + 1):
        lead = data[-back]
        if 0x80 <= lead < 0xC0:
            continue
        if lead < 0x80:
            return data
        needed = 2 if lead < 0xE0 else 3 if lead < 0xF0 else 4 if lead < 0xF8 else 5
        return data[:-back] if needed > back else data
    return b"" if len(data) < 4 else data


def trim_utf8_scrollback(raw: bytes, max_bytes: int) -> bytes:
    if not raw or max_bytes <= 0:
        return b""
    data = bytes(raw)
    if len(data) > max_bytes:
        data = data[-max_bytes:]
        while data and 0x80 <= data[0] < 0xC0:
            data = data[1:]
    return _drop_incomplete_utf8_tail(data)


@dataclass(frozen=True)
class TmuxReference:
    socket: str
    session: str

    @classmethod
    def for_session(cls, session_id: str) -> TmuxReference:
        try:
            ident = uuid.UUID(session_id).hex
        except (ValueError, AttributeError, TypeError) as exc:
            raise DevError("INVALID_SESSION", "终端会话编号无效", 400) from exc
        return cls("codepier_" + ident, "cp_" + ident)

    def prefix(self, binary: str = "tmux") -> str:
        if not re.fullmatch(r"codepier_[0-9a-f]{32}", self.socket) or not re.fullmatch(
            r"cp_[0-9a-f]{32}", self.session
        ):
            raise DevError("INVALID_TMUX_REFERENCE", "持久会话引用无效", 400)
        executable = (
            f"{_USER_TMUX_CHECK} && {_USER_TMUX_BINARY}"
            if binary == _USER_TMUX_TOKEN
            else shlex.quote(binary)
        )
        return executable + " -u -L " + shlex.quote(self.socket) + " -f /dev/null"

    def public(self) -> dict[str, str]:
        return {"socket": self.socket, "session": self.session}


async def run_ssh_control(
    agent,
    project: dict,
    remote_command: str,
    *,
    timeout: float = 15.0,
    max_bytes: int = 16384,
) -> tuple[int, bytes]:
    target = target_config(agent.config, project)
    shell = target["shell"]
    argv = ssh_argv(agent.config, project, tty=False) + [shell + " -c " + shlex.quote(remote_command)]
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"PATH", "HOME", "USER", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "SSH_AUTH_SOCK"}
    }
    env.update(agent.config.get("shell", {}).get("env", {}))
    enforce_argv(agent.config, project, argv, agent.state_dir, env)
    extra = (
        {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=agent.state_dir,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        **extra,
    )
    try:
        assert proc.stdout is not None
        chunks: list[bytes] = []
        total = 0
        async with asyncio.timeout(max(1.0, float(timeout))):
            while True:
                block = await proc.stdout.read(min(8192, max_bytes + 1 - total))
                if not block:
                    break
                chunks.append(block)
                total += len(block)
                if total > max_bytes:
                    break
            await proc.wait()
    except TimeoutError as exc:
        await agent.kill_process(proc, include_finished=True)
        raise DevError("SSH_TIMEOUT", "OpenSSH 控制探测超时", 504) from exc
    except asyncio.CancelledError:
        await agent.kill_process(proc, include_finished=True)
        raise
    raw = b"".join(chunks)[:max_bytes]
    return int(proc.returncode if proc.returncode is not None else 255), raw


def parse_tmux_probe(status: int, output: bytes) -> dict:
    if status == 127 and not output.strip():
        return {"available": False, "binary": None, "version": None, "reason": "TMUX_NOT_INSTALLED"}
    if status == 78 and not output.strip():
        return {
            "available": False,
            "binary": None,
            "version": None,
            "reason": "TMUX_LOCATION_UNSUPPORTED",
        }
    if status != 0:
        raise DevError("PERSISTENCE_PROBE_FAILED", "无法确认远端 tmux 能力", 502)
    fields = output.strip().splitlines()
    match = (
        re.fullmatch(rb"tmux (\d+)\.(\d+)[a-z]?(?:[^\r\n]*)", fields[1])
        if len(fields) == 2
        and fields[0] in tuple(x.encode() for x in (*_TMUX_PATHS, _USER_TMUX_TOKEN))
        else None
    )
    if not match:
        raise DevError("PERSISTENCE_PROBE_FAILED", "远端 tmux 路径或版本响应无法核验", 502)
    version = f"{int(match.group(1))}.{int(match.group(2))}"
    return {
        "available": True,
        "binary": fields[0].decode("ascii"),
        "version": version,
        "reason": None,
    }


async def probe_remote_tmux(agent, project: dict, *, timeout_seconds: float = 15.0) -> dict:
    status, output = await run_ssh_control(
        agent, project, _PROBE_SCRIPT, timeout=timeout_seconds, max_bytes=1024
    )
    return parse_tmux_probe(status, output)


async def ensure_remote_tmux_session(
    agent,
    project: dict,
    session_id: str,
    *,
    cols: int = 80,
    rows: int = 24,
    history_lines: int = 5000,
    recover: bool = False,
) -> tuple[TmuxReference, str, dict]:
    """Ensure or recover a dedicated isolated tmux session and return (ref, attach_cmd, probe)."""
    capability = await probe_remote_tmux(agent, project)
    if not capability["available"] or not capability["binary"]:
        raise DevError(
            capability.get("reason") or "TMUX_NOT_INSTALLED",
            "远端 VPS 未安装受信任路径下的 tmux；未回退为非持久终端",
            409,
        )
    ref = TmuxReference.for_session(session_id)
    prefix = ref.prefix(capability["binary"])
    version_parts = tuple(map(int, capability["version"].split(".")))
    has_cmd = prefix + " has-session -t " + shlex.quote(ref.session)
    status, out = await run_ssh_control(agent, project, has_cmd, timeout=10.0, max_bytes=4096)
    exists = status == 0
    if recover:
        if not exists:
            raise DevError("REMOTE_SESSION_MISSING", "原持久 tmux 会话已不存在，未伪造新会话", 409)
        return ref, prefix + " attach-session -d -t " + shlex.quote(ref.session), capability
    if exists:
        raise DevError("REMOTE_SESSION_EXISTS", "该持久 tmux 会话已存在，请恢复原会话", 409)
    window_sizing = (
        "set-window-option -g aggressive-resize on"
        if version_parts < (2, 9)
        else "set-window-option -g window-size latest"
    )
    create_cmd = (
        prefix
        + " start-server"
        + " \\; set-option -sg escape-time 10"
        + f" \\; set-option -g history-limit {int(history_lines)}"
        + " \\; set-option -g status off"
        + " \\; set-option -g mouse on"
        + f" \\; {window_sizing}"
        + " \\; new-session -d -s "
        + shlex.quote(ref.session)
        + f" -x {int(cols)} -y {int(rows)}"
        + " \\; set-option -g destroy-unattached off"
        + " \\; set-option -s exit-empty on"
    )
    c_status, _ = await run_ssh_control(agent, project, create_cmd, timeout=15.0, max_bytes=4096)
    if c_status != 0:
        raise DevError("SSH_SESSION_UNCERTAIN", "远端持久 tmux 会话创建结果未确认", 502)
    v_status, _ = await run_ssh_control(agent, project, has_cmd, timeout=10.0, max_bytes=4096)
    if v_status != 0:
        raise DevError("REMOTE_SESSION_MISSING", "远端持久 tmux 会话创建后立即退出", 409)
    return ref, prefix + " attach-session -d -t " + shlex.quote(ref.session), capability


async def capture_remote_tmux_scrollback(
    agent,
    project: dict,
    session_id: str,
    *,
    binary: str,
    lines: int = 200,
    max_bytes: int = 131072,
) -> bytes:
    ref = TmuxReference.for_session(session_id)
    bounded_lines = min(2000, max(1, int(lines)))
    bounded_bytes = min(131072, max(1, int(max_bytes)))
    cmd = f"{ref.prefix(binary)} capture-pane -e -p -S -{bounded_lines} -t {shlex.quote(ref.session)}"
    status, output = await run_ssh_control(
        agent, project, cmd, timeout=10.0, max_bytes=bounded_bytes
    )
    if status != 0 or not output:
        return b""
    return trim_utf8_scrollback(output, bounded_bytes)


async def kill_remote_tmux_session(agent, project: dict, session_id: str, *, binary: str) -> dict:
    ref = TmuxReference.for_session(session_id)
    prefix = ref.prefix(binary)
    has_cmd = prefix + " has-session -t " + shlex.quote(ref.session)
    status, _ = await run_ssh_control(agent, project, has_cmd, timeout=10.0, max_bytes=4096)
    if status != 0:
        return {"ended": True, "already_missing": True}
    await run_ssh_control(
        agent, project, prefix + " kill-session -t " + shlex.quote(ref.session), timeout=10.0
    )
    return {"ended": True}
