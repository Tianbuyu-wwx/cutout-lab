"""Own desktop inference processes and their descendants."""

import atexit
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import threading
import uuid


if os.name == "nt":
    kernel = c.WinDLL("kernel32", use_last_error=True)
    for name, result, args in (
        ("CreateJobObjectW", w.HANDLE, (c.c_void_p, w.LPCWSTR)),
        ("OpenJobObjectW", w.HANDLE, (w.DWORD, w.BOOL, w.LPCWSTR)),
        ("SetInformationJobObject", w.BOOL, (w.HANDLE, c.c_int, c.c_void_p, w.DWORD)),
        ("AssignProcessToJobObject", w.BOOL, (w.HANDLE, w.HANDLE)),
        ("TerminateJobObject", w.BOOL, (w.HANDLE, w.UINT)),
        ("GetCurrentProcess", w.HANDLE, ()),
        ("GetProcessAffinityMask", w.BOOL, (w.HANDLE, c.POINTER(c.c_size_t), c.POINTER(c.c_size_t))),
        ("SetProcessAffinityMask", w.BOOL, (w.HANDLE, c.c_size_t)),
        ("CloseHandle", w.BOOL, (w.HANDLE,)),
    ):
        function = getattr(kernel, name)
        function.restype, function.argtypes = result, args


class BasicLimits(c.Structure):
    _fields_ = [
        ("process_time", c.c_longlong), ("job_time", c.c_longlong), ("flags", w.DWORD),
        ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t),
        ("active_limit", w.DWORD), ("affinity", c.c_size_t),
        ("priority", w.DWORD), ("scheduling", w.DWORD),
    ]


class ExtendedLimits(c.Structure):
    _fields_ = [("basic", BasicLimits), ("io", c.c_ulonglong * 6), ("memory", c.c_size_t * 4)]


def make_job(name):
    handle = kernel.CreateJobObjectW(None, name)
    if not handle:
        raise c.WinError(c.get_last_error())
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(handle, 9, c.byref(limits), c.sizeof(limits)):
        error = c.WinError(c.get_last_error())
        kernel.CloseHandle(handle)
        raise error
    return handle


GAME_CPU_PERCENT = 15
CPU_AFFINITY_FALLBACK = "CUTOUT_LAB_CPU_AFFINITY"


def cap_job_cpu(handle, percent):
    # JobObjectCpuRateControlInformation, ENABLE | HARD_CAP.
    limits = (w.DWORD * 2)(0x0001 | 0x0004, percent * 100)
    return bool(kernel.SetInformationJobObject(handle, 15, c.byref(limits), c.sizeof(limits)))


def limit_current_affinity(percent):
    process = kernel.GetCurrentProcess()
    allowed, system = c.c_size_t(), c.c_size_t()
    if not kernel.GetProcessAffinityMask(process, c.byref(allowed), c.byref(system)):
        raise c.WinError(c.get_last_error())
    mask = allowed.value
    selected = 0
    for _ in range(max(1, mask.bit_count() * percent // 100)):
        bit = mask & -mask
        selected |= bit
        mask ^= bit
    if not kernel.SetProcessAffinityMask(process, selected):
        raise c.WinError(c.get_last_error())


_lock = threading.Lock()
_active = set()
_closing = False


class ManagedProcess:
    def __init__(self, process, job):
        self.process = process
        self.job = job

    def _release(self, terminate=False):
        with _lock:
            if self.job:
                if terminate:
                    kernel.TerminateJobObject(self.job, 1)
                kernel.CloseHandle(self.job)
                self.job = None
            _active.discard(self)

    def poll(self):
        code = self.process.poll()
        if code is not None:
            self._release()
        return code

    def wait(self, timeout=None):
        code = self.process.wait(timeout=timeout)
        self._release()
        return code

    def kill(self):
        self._release(terminate=True)
        if self.process.poll() is None:
            try:
                if os.name == "nt":
                    self.process.kill()
                else:
                    os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def launch(python, script, *args, cpu_percent=None, **options):
    with _lock:
        if _closing:
            raise RuntimeError("程序正在退出")
        command = [python, "-B", "-u", "-X", "utf8"]
        options["env"] = {**(options.get("env") or os.environ), "PYTHONIOENCODING": "utf-8"}
        options["env"].pop(CPU_AFFINITY_FALLBACK, None)
        job = None
        if os.name == "nt":
            name = "CutoutLab-" + uuid.uuid4().hex
            job = make_job(name)
            if cpu_percent is not None and not cap_job_cpu(job, cpu_percent):
                options["env"][CPU_AFFINITY_FALLBACK] = str(cpu_percent)
            command.extend((str(Path(__file__).resolve()), name))
            options["creationflags"] = options.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        else:
            options["start_new_session"] = True
        try:
            child = ManagedProcess(subprocess.Popen(command + [str(script), *args], **options), job)
        except BaseException:
            if job:
                kernel.CloseHandle(job)
            raise
        _active.add(child)
        return child


@atexit.register
def shutdown_processes():
    global _closing
    with _lock:
        _closing = True
        children = tuple(_active)
    for child in children:
        child.kill()


if __name__ == "__main__":
    name, script, *args = sys.argv[1:]
    # Join before loading a model. A vanished job means the desktop already exited.
    handle = kernel.OpenJobObjectW(0x0001, False, name)  # JOB_OBJECT_ASSIGN_PROCESS
    if not handle:
        raise c.WinError(c.get_last_error())
    try:
        if not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
            raise c.WinError(c.get_last_error())
    finally:
        kernel.CloseHandle(handle)
    if percent := os.environ.pop(CPU_AFFINITY_FALLBACK, None):
        limit_current_affinity(int(percent))
    sys.argv = [script, *args]
    sys.path[0] = str(Path(script).resolve().parent)
    runpy.run_path(script, run_name="__main__")
