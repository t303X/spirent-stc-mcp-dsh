"""Windows Job Object: kill the tclsh child when the MCP process dies."""
from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes

KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
TH32CS_SNAPTHREAD = 0x00000004
THREAD_SUSPEND_RESUME = 0x0002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
RESUME_FAILED = 0xFFFFFFFF


class _LARGE_INTEGER(ctypes.Union):
    _fields_ = [("QuadPart", ctypes.c_longlong)]


class _BASIC(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", _LARGE_INTEGER),
        ("PerJobUserTimeLimit", _LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _EXTENDED(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC),
        ("IoInfo", _IO),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _THREADENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", wintypes.LONG),
        ("tpDeltaPri", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
    ]


class JobObject:
    def __init__(self, *, required: bool = False) -> None:
        self.handle = None
        self._k32 = None
        self._required = required
        if os.name == "nt":
            try:
                self._create()
            except OSError:
                if required:
                    raise

    def _create(self) -> None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
        k32.Thread32Next.argtypes = k32.Thread32First.argtypes
        k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenThread.restype = wintypes.HANDLE
        k32.ResumeThread.argtypes = [wintypes.HANDLE]
        k32.ResumeThread.restype = wintypes.DWORD
        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = _EXTENDED()
        info.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(
            handle, JobObjectExtendedLimitInformation,
            ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            error = ctypes.get_last_error()
            k32.CloseHandle(handle)
            raise ctypes.WinError(error)
        self.handle, self._k32 = handle, k32

    def assign(self, proc: subprocess.Popen) -> bool:
        if self.handle is None or self._k32 is None:
            return False
        if self._k32.AssignProcessToJobObject(self.handle, int(proc._handle)):
            return True
        if self._required:
            raise ctypes.WinError(ctypes.get_last_error())
        return False

    def resume(self, proc: subprocess.Popen) -> None:
        k32 = self._k32
        if k32 is None:
            return
        # Popen closes the thread handle. The suspended process has only its primary thread.
        snapshot = k32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
        if snapshot == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        entry = _THREADENTRY32()
        try:
            entry.dwSize = ctypes.sizeof(entry)
            found = k32.Thread32First(snapshot, ctypes.byref(entry))
            while found:
                if entry.th32OwnerProcessID == proc.pid:
                    thread = k32.OpenThread(THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                    if not thread:
                        raise ctypes.WinError(ctypes.get_last_error())
                    try:
                        if k32.ResumeThread(thread) == RESUME_FAILED:
                            raise ctypes.WinError(ctypes.get_last_error())
                    finally:
                        k32.CloseHandle(thread)
                    return
                entry.dwSize = ctypes.sizeof(entry)
                found = k32.Thread32Next(snapshot, ctypes.byref(entry))
            raise OSError(f"Cannot find primary thread of suspended process {proc.pid}")
        finally:
            k32.CloseHandle(snapshot)

    def close(self) -> None:
        if self.handle and self._k32:
            self._k32.CloseHandle(self.handle)
            self.handle = None


def confined_flags() -> int:
    """Start a child suspended so it cannot run before Job Object assignment."""
    return CREATE_NO_WINDOW | CREATE_SUSPENDED if os.name == "nt" else 0


def contain(job: JobObject, proc: subprocess.Popen, flags: int) -> None:
    """Assign a suspended child to its Job Object, then resume it.

    Raises OSError when the child cannot be isolated. The caller owns the
    process and must kill it, because a suspended child never runs on its own.
    """
    if not flags:
        return
    if not job.assign(proc):
        raise OSError("Could not assign the child process to its Job Object")
    job.resume(proc)
