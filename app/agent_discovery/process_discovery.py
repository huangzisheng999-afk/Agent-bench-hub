"""Single-pass read-only running process discovery without injection, hooks, or admin rights."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import time

from .validation import is_generic_host_exe


@dataclass(frozen=True)
class RunningProcessInfo:
    pid: int
    exe_name: str
    exe_path: Path | None = None


_CACHE_TTL = 2.5
_LAST_SNAPSHOT: tuple[float, list[RunningProcessInfo]] = (0.0, [])


def snapshot_running_processes(*, cache_ttl: float = _CACHE_TTL) -> list[RunningProcessInfo]:
    """Read-only snapshot of running processes (PID, exe name, full image path when accessible)."""
    global _LAST_SNAPSHOT
    now = time.monotonic()
    ts, cached = _LAST_SNAPSHOT
    if cache_ttl > 0 and now - ts < cache_ttl and cached:
        return list(cached)

    items: list[RunningProcessInfo] = []
    if os.name == 'nt':
        try:
            from ctypes import wintypes
            kernel32 = ctypes.windll.kernel32
            TH32CS_SNAPPROCESS = 0x00000002
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ('dwSize', wintypes.DWORD),
                    ('cntUsage', wintypes.DWORD),
                    ('th32ProcessID', wintypes.DWORD),
                    ('th32DefaultHeapID', ctypes.c_void_p),
                    ('th32ModuleID', wintypes.DWORD),
                    ('cntThreads', wintypes.DWORD),
                    ('th32ParentProcessID', wintypes.DWORD),
                    ('pcPriClassBase', ctypes.c_long),
                    ('dwFlags', wintypes.DWORD),
                    ('szExeFile', wintypes.WCHAR * 260),
                ]

            snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if snap and snap != wintypes.HANDLE(-1).value:
                try:
                    entry = PROCESSENTRY32W()
                    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                    buf = ctypes.create_unicode_buffer(1024)
                    ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
                    while ok:
                        pid = int(entry.th32ProcessID)
                        exe_name = (entry.szExeFile or '').strip()
                        if pid and exe_name:
                            exe_path: Path | None = None
                            hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                            if hproc:
                                try:
                                    size = wintypes.DWORD(len(buf))
                                    if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                                        cand = Path(buf.value)
                                        if cand.is_file():
                                            exe_path = cand
                                finally:
                                    kernel32.CloseHandle(hproc)
                            items.append(RunningProcessInfo(pid=pid, exe_name=exe_name, exe_path=exe_path))
                        ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
                finally:
                    kernel32.CloseHandle(snap)
        except Exception:
            pass
    _LAST_SNAPSHOT = (now, items)
    return list(items)


def running_exe_map(processes: list[RunningProcessInfo] | None = None) -> dict[str, list[Path]]:
    """Map lowercase exe name -> unique resolved executable Paths, excluding generic hosts."""
    procs = snapshot_running_processes() if processes is None else processes
    out: dict[str, list[Path]] = {}
    seen_per_name: dict[str, set[str]] = {}
    for p in procs:
        low = p.exe_name.lower()
        if is_generic_host_exe(low) or p.exe_path is None:
            continue
        norm = os.path.normcase(str(p.exe_path))
        seen = seen_per_name.setdefault(low, set())
        if norm not in seen:
            seen.add(norm)
            out.setdefault(low, []).append(p.exe_path)
    return out
