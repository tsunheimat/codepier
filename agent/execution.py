"""Target-specific process plans and a shared one-shot process supervisor."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import shutil

from agent.shell import prepare_shell, shell_denial
from agent.ssh import remote_script, ssh_argv, ssh_error, target_config
from shared.execution_policy import enforce_argv
from shared.util import DevError


@dataclass(frozen=True)
class CommandSpec:
    argv: list[str]
    cwd: Path
    env: dict[str, str]
    inherit_env: bool
    remote: bool = False
    shell: str | None = None


class LocalBackend:
    def __init__(self, agent):
        self.agent = agent

    def plan(self, project, args, *, session=False, tty=False):
        root, local = self.agent.engine.root(project, True)
        denial = shell_denial(self.agent.config, project, local)
        if denial:
            raise DevError(*denial, 403)
        shell = self.agent.config['shell']
        requested = None
        if session:
            cwd = self.agent.engine.path(root, args.get('cwd', '.'))
            if not cwd.is_dir():
                raise DevError('INVALID_CWD', 'The selected working directory is not a directory')
            requested = args.get('shell') or ('powershell' if os.name == 'nt' else 'sh')
            if requested not in {'sh', 'bash', 'zsh', 'powershell', 'cmd'}:
                raise DevError('SESSION_SHELL_UNSUPPORTED', 'The selected Session shell is unsupported', 409)
            if requested == 'cmd' and (os.name != 'nt' or not tty):
                raise DevError('SESSION_SHELL_UNSUPPORTED', 'cmd is an interactive Windows PTY shell; use PowerShell for persistent exec', 409)
            names = {'powershell': ['pwsh', 'powershell'], 'cmd': ['cmd.exe']}.get(requested, [requested])
            path = shell['env'].get('PATH', os.environ.get('PATH'))
            executable = next((found for name in names if (found := shutil.which(name, path=path))), None)
            if not executable:
                raise DevError('SESSION_SHELL_MISSING', 'The requested shell is not installed on this Runner', 409)
            if requested == 'powershell':
                from agent.session_powershell import argv as powershell_argv
                argv = [executable, '-NoLogo', '-NoProfile', '-NoExit'] if tty else powershell_argv(executable)
            elif requested == 'cmd':
                argv = [executable, '/D', '/Q', '/K']
            else:
                argv = [executable, '-i' if tty else '-s']
            env = {**shell['env'], **args.get('env', {})}
        elif args.get('command'):
            # Routed project calls already bound their structured cwd. The
            # internal full-shell entry retains its explicit OS-account scope.
            argv, cwd, env = prepare_shell(self.agent.config, project, local, root, args)
        else:
            if args['timeout_seconds'] > shell['max_timeout_seconds']:
                raise DevError('SHELL_TIMEOUT_LIMIT', 'Execution timeout exceeds the local limit', 400)
            cwd = self.agent.engine.path(root, args.get('cwd', '.'))
            if not cwd.is_dir():
                raise DevError('INVALID_CWD', 'The selected working directory is not a directory')
            argv, env = list(args['argv']), {**shell['env'], **args.get('env', {})}
        return CommandSpec(argv, cwd, env, shell['inherit_env'], shell=requested)


class SSHBackend:
    def __init__(self, agent):
        self.agent = agent

    def plan(self, project, args, *, session=False, tty=False, remote_exec: str | None = None):
        target = target_config(self.agent.config, project)
        # Opening a retained shell is not a 3600-second command. The manager
        # bounds connection setup and applies the command ceiling per session.exec.
        if not session and args.get('timeout_seconds', 1) > self.agent.config['ssh']['max_timeout_seconds']:
            raise DevError('SSH_TIMEOUT_LIMIT', 'Requested timeout exceeds the Runner SSH limit')
        shell = target['shell']
        if session and args.get('shell') is not None and args['shell'] != shell:
            raise DevError('SSH_SHELL_MISMATCH', 'Use the shell configured for this saved SSH target', 409)
        if remote_exec is not None:
            script = remote_script(args, remote_exec)
        elif session:
            script = remote_script(args, 'exec ' + shell + (' -i' if tty else ' -s'))
        else:
            script = remote_script(args, args['command'])
        argv = ssh_argv(self.agent.config, project, tty=tty) + [shell + ' -c ' + shlex.quote(script)]
        # Remote cwd is deliberately not a project folder on the launcher.
        return CommandSpec(argv, self.agent.state_dir, dict(self.agent.config.get('shell', {}).get('env', {})),
                           True, remote=True, shell=shell)


class ProcessSupervisor:
    def __init__(self, agent):
        self.agent = agent

    async def run(self, operation_id, project, args):
        backend = SSHBackend(self.agent) if project.get('_vps_context') else LocalBackend(self.agent)
        spec = backend.plan(project, args)
        # Preserve local execution policy in addition to the Hub's resource checks.
        enforce_argv(self.agent.config, project, spec.argv, spec.cwd, spec.env)
        result = await self.agent.run_process(operation_id, spec.argv, spec.cwd, args['timeout_seconds'],
            stream=True, task_env=spec.env, full_access=True, inherit_env=spec.inherit_env, execution_project=project)
        if spec.remote:
            code = result.get('exit_code')
            # A killed local client (POSIX signal or Windows status) cannot
            # report the remote command's exit status or prove it stopped.
            uncertain = bool(result.get('cancelled') or result.get('timed_out')
                             or code is None or code < 0 or code >= 255)
            result.update(ssh_error=ssh_error(result), outcome_uncertain=uncertain,
                          remote_execution_uncertain=uncertain)
        else:
            result['cwd'] = str(spec.cwd)
            if args.get('command'):
                result['shell'] = spec.argv[:-1]
        return result
