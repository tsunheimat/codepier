"""Windows Session transport backed by ConPTY and retained process handles.

Session ConPTY owns its synchronous channels so every write has a real
byte-count acknowledgement. No plain-pipe fallback masquerades as a PTY.
"""
from __future__ import annotations

import asyncio
import threading

from agent.session_conpty import capabilities, create_pty
from shared.util import DevError


class ProcessJob:
    """Own process handles and a kill-on-close job; never terminate by stale PID."""
    def __init__(self, pid):
        import ctypes as c
        from ctypes import wintypes as w
        self.c = c
        self.kernel = c.WinDLL('kernel32', use_last_error=True)
        k = self.kernel
        signatures = {
            'OpenProcess': ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
            'CreateJobObjectW': ([c.c_void_p, w.LPCWSTR], w.HANDLE),
            'SetInformationJobObject': ([w.HANDLE, c.c_int, c.c_void_p, w.DWORD], w.BOOL),
            'AssignProcessToJobObject': ([w.HANDLE, w.HANDLE], w.BOOL),
            'TerminateJobObject': ([w.HANDLE, w.UINT], w.BOOL),
            'TerminateProcess': ([w.HANDLE, w.UINT], w.BOOL),
            'WaitForSingleObject': ([w.HANDLE, w.DWORD], w.DWORD),
            'GetExitCodeProcess': ([w.HANDLE, c.POINTER(w.DWORD)], w.BOOL),
            'CloseHandle': ([w.HANDLE], w.BOOL),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(k, name)
            fn.argtypes = args
            fn.restype = result

        class Basic(c.Structure):
            _fields_ = [('process_time', c.c_longlong), ('job_time', c.c_longlong),
                        ('flags', w.DWORD), ('minimum', c.c_size_t), ('maximum', c.c_size_t),
                        ('active', w.DWORD), ('affinity', c.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]

        class Counters(c.Structure):
            _fields_ = [(name, c.c_ulonglong) for name in ('read_ops', 'write_ops', 'other_ops', 'read_bytes', 'write_bytes', 'other_bytes')]

        class Limits(c.Structure):
            _fields_ = [('basic', Basic), ('io', Counters), ('process_memory', c.c_size_t),
                        ('job_memory', c.c_size_t), ('peak_process', c.c_size_t), ('peak_job', c.c_size_t)]

        self.process = k.OpenProcess(0x00100000 | 0x0400 | 0x0100 | 0x0001, False, int(pid))
        self.job = None
        if not self.process:
            raise c.WinError(c.get_last_error())
        try:
            self.job = k.CreateJobObjectW(None, None)
            if not self.job:
                raise c.WinError(c.get_last_error())
            limits = Limits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k.SetInformationJobObject(self.job, 9, c.byref(limits), c.sizeof(limits)):
                raise c.WinError(c.get_last_error())
            if not k.AssignProcessToJobObject(self.job, self.process):
                raise c.WinError(c.get_last_error())
        except BaseException:
            k.TerminateProcess(self.process, 1)
            k.WaitForSingleObject(self.process, 3000)
            self.close()
            raise

    def alive(self):
        result = self.kernel.WaitForSingleObject(self.process, 0)
        if result == 0xFFFFFFFF:
            raise self.c.WinError(self.c.get_last_error())
        return result == 0x102

    def exit_code(self):
        if self.alive():
            return None
        from ctypes import wintypes
        code = wintypes.DWORD()
        if not self.kernel.GetExitCodeProcess(self.process, self.c.byref(code)):
            raise self.c.WinError(self.c.get_last_error())
        return int(code.value)

    def terminate(self):
        if self.job and not self.kernel.TerminateJobObject(self.job, 1):
            raise self.c.WinError(self.c.get_last_error())

    def close(self):
        if self.job:
            self.kernel.CloseHandle(self.job)
            self.job = None
        if self.process:
            self.kernel.CloseHandle(self.process)
            self.process = None


async def native_call(function, *args):
    """An input pipe may block; do not block the loop or its shutdown executor.

The process Job owns cancellation. A daemon worker retains the exact native
object until the call ends; cancellation never causes an automatic second write.
"""
    loop = asyncio.get_running_loop()
    result = loop.create_future()

    def finish(value=None, error=None):
        if not result.done():
            if error is None:
                result.set_result(value)
            else:
                result.set_exception(error)

    def run():
        try:
            value = function(*args)
        except Exception as exc:
            if not loop.is_closed():
                loop.call_soon_threadsafe(finish, None, exc)
        else:
            if not loop.is_closed():
                loop.call_soon_threadsafe(finish, value)

    threading.Thread(target=run, name='codepier-session-io', daemon=True).start()
    return await result


class ConPTYProcess:
    stdin = None
    stdout = None
    stderr = None

    def __init__(self, native, guard):
        self.native, self.guard = native, guard
        self.pid = int(native.pid)
        self._exit_code = None

    @classmethod
    def start(cls, argv, cwd, env, rows, cols):
        availability = capabilities()
        if not availability['available']:
            raise DevError('PTY_PLATFORM_UNSUPPORTED', availability['reason'], 409)
        native = create_pty(argv, str(cwd), env, rows, cols)
        guard = None
        try:
            guard = ProcessJob(int(native.pid))
            native.resume()  # The child cannot execute before Job ownership exists.
        except BaseException:
            if guard is not None:
                guard.terminate()
                guard.close()
            native.close()
            raise
        return cls(native, guard)

    @property
    def returncode(self):
        if self.guard is not None:
            code = self.guard.exit_code()
            if code is not None:
                self._exit_code = code
        return self._exit_code

    async def wait(self):
        while self.returncode is None:
            await asyncio.sleep(0.02)
        return self.returncode

    def terminate(self):
        if self.guard is not None:
            self.guard.terminate()

    kill = terminate

    def read(self):
        if self.native is None:
            return b''
        data = self.native.read(blocking=False)
        return data.encode('utf-8') if isinstance(data, str) else data

    async def write(self, data: bytes) -> int:
        try:
            text = data.decode('utf-8', errors='strict')
        except UnicodeDecodeError as exc:
            raise DevError('PTY_ENCODING_UNSUPPORTED', 'ConPTY input must be a complete UTF-8 sequence; no bytes were sent') from exc
        count = await native_call(self.native.write, text)
        if type(count) is not int or not 0 <= count <= len(data):
            raise OSError('ConPTY did not confirm its original write length')
        return count

    def resize(self, rows, cols):
        self.native.set_size(cols, rows)

    def release(self):
        if self.guard is not None:
            self._exit_code = self.guard.exit_code()
            self.guard.close()
            self.guard = None
        if self.native is not None:
            self.native.close()
            self.native = None
