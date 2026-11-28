"""Windows Job Object: kill the tclsh child when the MCP process dies."""
from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes

KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9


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


class JobObject:
    def __init__(self) -> None:
        self.handle = None
        self._k32 = None
        if os.name == "nt":
            try:
                self._create()
            except OSError:
                self.handle = None

    def _create(self) -> None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = _EXTENDED()
        info.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(
            handle, JobObjectExtendedLimitInformation,
            ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            k32.CloseHandle(handle)
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle, self._k32 = handle, k32

    def assign(self, proc: subprocess.Popen) -> bool:
        if not self.handle or not self._k32:
            return False
        try:
            return bool(self._k32.AssignProcessToJobObject(
                self.handle, wintypes.HANDLE(int(proc._handle))))
        except (OSError, ValueError, AttributeError):
            return False

    def close(self) -> None:
        if self.handle and self._k32:
            self._k32.CloseHandle(self.handle)
            self.handle = None
