from __future__ import annotations
import argparse
import asyncio
from contextlib import contextmanager, nullcontext
import json
import os
import signal
import sys
from pathlib import Path
from shared.util import atomic_json, VERSION
from agent.config import validate_config

DEFAULT = Path.home() / ".codepier-agent" / "config.json"


@contextmanager
def parent_stdin_guard(loop, stop):
    """The managed parent's private pipe is authority, never a PID/state file.

    A daemon reader works on POSIX and Windows. EOF requests graceful shutdown;
    a bounded hard exit also releases the state lock if startup/the loop hangs.
    Ordinary standalone Agent launches never enter this context.
    """
    import threading
    finished = threading.Event()

    def watch():
        try:
            while os.read(sys.stdin.fileno(), 1):
                pass
        except OSError:
            pass
        if finished.is_set():
            return
        try:
            loop.call_soon_threadsafe(stop)
        except RuntimeError:
            pass
        if not finished.wait(8):
            os._exit(0)

    threading.Thread(target=watch, name="agent-parent-liveness", daemon=True).start()
    try:
        yield
    finally:
        finished.set()


def main():
    from agent.memory_relief import configure as configure_memory_relief
    configure_memory_relief()
    # Redirected Windows service logs can use a legacy code page. Logging a
    # localized status line must never tear down an authenticated connection.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='backslashreplace')
    parser = argparse.ArgumentParser(description="CodePier 家用 Agent — 只主动连接，不开放家里端口")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--config", default=None, help="配置路径（放在子命令之前）")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="导入面板下载的配对文件")
    init.add_argument("--pairing-file")
    init.add_argument("--re-pair", action="store_true", help="仅更新同一设备的配对凭据，保留目录、任务与能力配置")
    init.add_argument("--allow", action="append", help="可多次指定本机授权目录")
    init.add_argument("--hub")
    init.add_argument("--shell", choices=("full", "disabled"), help="新安装默认开启当前用户 Shell 和目录任务；disabled 同时关闭新目录任务。重新配对保持原权限")
    run_parser = sub.add_parser("run", help="连接并保持运行（前台诊断）")
    run_parser.add_argument("--supervised", action="store_true", help=argparse.SUPPRESS)
    parent_guard = run_parser.add_mutually_exclusive_group()
    parent_guard.add_argument("--parent-stdin", action="store_true", help=argparse.SUPPRESS)
    parent_guard.add_argument("--local-stdio", action="store_true", help=argparse.SUPPRESS)
    config = sub.add_parser("configure", help="修改地址、端口或目录授权；运行中的 Agent 会自动重连")
    config.add_argument("--hub")
    config.add_argument("--allow", action="append", help="替换授权目录列表")
    config.add_argument("--shell", choices=("full", "disabled"), help="本机开启/关闭当前用户完整 Shell 权限；full 授权所有允许执行的项目")
    sub.add_parser("show", help="显示配置摘要，不显示密钥")
    args = parser.parse_args()
    if args.command == "run" and args.local_stdio and not args.supervised:
        parser.error("--local-stdio requires --supervised")
    # Only the current installation is a default. An explicit --config remains
    # an operator-selected path; no old directory discovery or adoption occurs.
    path = (Path(args.config).expanduser() if args.config else DEFAULT).resolve()
    if args.command == "init":
        if path.exists() and not args.re_pair:
            parser.error(f"配置已存在：{path}；修改地址请使用 configure，重新配对请使用 init --re-pair --pairing-file，保留原目录授权和任务配置")
        pairing = Path(args.pairing_file or input("面板下载的配对 JSON 文件路径：").strip().strip('"')).expanduser()
        try:
            c = json.loads(pairing.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            parser.error(f"无法读取配对文件：{exc}")
        required = {"device_id", "secret", "hub_url"}
        if not isinstance(c, dict) or not required.issubset(c):
            parser.error("配对文件缺少 device_id / secret / hub_url")
        if args.re_pair:
            try:
                if args.allow is not None or args.shell is not None:
                    raise ValueError('--re-pair 不接受 --allow 或 --shell；原目录授权和执行能力不会改变')
                before=path.read_bytes();existing=json.loads(before)
                validate_config(existing,path)
                if existing.get('device_id')!=c['device_id']:
                    raise ValueError('配对文件不属于此设备；原配置未修改')
                replacement={**existing,'secret':c['secret'],'hub_url':args.hub or c['hub_url']}
                validate_config(replacement,path)
                from datetime import datetime,timezone
                backup=path.with_name(path.name+'.before-repair-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
                with backup.open('xb') as stream:
                    os.chmod(backup,0o600);stream.write(before);stream.flush();os.fsync(stream.fileno())
                if path.read_bytes()!=before:
                    raise ValueError('配置在核对期间已改变；未覆盖更新，请重新核对')
                atomic_json(path,replacement)
            except (OSError,ValueError,RecursionError) as exc:
                parser.error(str(exc))
            print('同一设备已重新配对；目录授权、任务、能力配置与历史路径均已保留。请按原维护流程重启 Agent。')
            return
        c = {k: c[k] for k in ("device_id", "secret", "hub_url", "name") if k in c}
        c["hub_url"] = args.hub or c["hub_url"]
        roots = args.allow or [input("授权项目的父目录（例如 D:\\Projects 或 /home/me/projects）：").strip().strip('"')]
        if not all(x and Path(x).expanduser().is_dir() for x in roots):
            parser.error("每个授权目录必须已经存在于这台电脑")
        execution = args.shell != "disabled"
        c["allowed_roots"] = [{"path": str(Path(x).expanduser().resolve()), "writable": True, "allow_tasks": execution} for x in roots]
        c["shell"] = {"enabled": execution, "projects": ["*"] if execution else []}
        c["state_dir"] = str(path.parent / "state")
        c["tasks"] = {}
        try:
            c = validate_config(c, path)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        atomic_json(path, c)
        print("本机 Shell / 目录任务：" + ("已开启。Shell 使用当前系统用户权限，不是目录沙箱；仍需面板项目与客户端执行授权。" if execution else "已关闭。"))
        print(f"已保存：{path}\n连接地址：{c['hub_url']}\n启动：python -m agent --config \"{path}\" run\n配对文件含设备密钥，请妥善保管或删除。")
        if os.name == "nt":
            print("Windows 请通过文件属性/NTFS ACL 限制配置目录权限，仅允许当前用户读取。")
    elif args.command in {"configure", "show"}:
        try:
            c = validate_config(json.loads(path.read_text(encoding="utf-8")), path)
        except (OSError, ValueError, RecursionError) as exc:
            parser.error(f"无法读取有效配置：{exc}")
        if args.command == "configure":
            c["hub_url"] = args.hub or (c["hub_url"] if args.shell or args.allow is not None else input(f"面板地址/IP:端口 [{c['hub_url']}]：").strip() or c["hub_url"])
            if args.allow is not None:
                if not all(Path(x).expanduser().is_dir() for x in args.allow):
                    parser.error("授权目录必须存在")
                c["allowed_roots"] = [{"path": str(Path(x).expanduser().resolve()), "writable": True, "allow_tasks": False} for x in args.allow]
            if args.shell:
                c["shell"]["enabled"] = args.shell == "full"
                if args.shell == "full":
                    c["shell"]["projects"] = ["*"]
                    for root in c["allowed_roots"]:
                        if root.get("writable", True):
                            root["allow_tasks"] = True
            try:
                c = validate_config(c, path)
            except (ValueError, OSError) as exc:
                parser.error(str(exc))
            atomic_json(path, c)
            print("配置已保存。运行中的 Agent 将自动加载并重新连接；迁移面板时需要保留云端数据与设备密钥。")
        public = {k: v for k, v in c.items() if k != "secret"}
        # Local task environment values can contain credentials; show names only.
        public["tasks"] = {name: {**task, **({"env": {k: "<redacted>" for k in task["env"]}} if "env" in task else {})} for name, task in public.get("tasks", {}).items()}
        if "shell" in public:
            public["shell"] = {**public["shell"], "env": {k: "<redacted>" for k in public["shell"].get("env", {})}}
        print(json.dumps(public, ensure_ascii=False, indent=2))
    else:
        async def run():
            from agent.service_watchdog import is_supervised, watch_event_loop
            loop = asyncio.get_running_loop()
            agent = None
            stopping = False
            def stop():
                nonlocal stopping
                stopping = True
                if agent is not None:
                    asyncio.create_task(agent.stop())
            if args.local_stdio:
                from shared.local_transport import StdioTransport
                guard = StdioTransport.from_stdio(loop, stop)
            else:
                guard = parent_stdin_guard(loop, stop) if args.parent_stdin else nullcontext()
            with guard:
                with watch_event_loop() if args.supervised or is_supervised() else nullcontext():
                    # In IPC mode reserve stdout and start the EOF guard even
                    # before importing the execution engine or acquiring its lock.
                    from agent.runner import Agent
                    agent = Agent(path)
                    if stopping:
                        await agent.stop()
                    for sig in (signal.SIGINT, signal.SIGTERM):
                        try:
                            loop.add_signal_handler(sig, stop)
                        except (NotImplementedError, RuntimeError):
                            pass
                    await agent.run(local_transport=guard if args.local_stdio else None)
        try:
            asyncio.run(run())
        except KeyboardInterrupt:
            pass

if __name__ == "__main__":
    main()
