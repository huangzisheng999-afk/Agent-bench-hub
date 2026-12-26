"""Read-only MSIX / AppX package and Windows App Execution Alias discovery."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import re


@dataclass(frozen=True)
class MsixPackageInfo:
    package_family: str
    package_full_name: str = ''
    version: str = ''
    install_location: str = ''
    installed: bool = False


_PKG_VER_RE = re.compile(r'_(\d+\.\d+\.\d+\.\d+)_')


def query_msix_package(package_family: str) -> MsixPackageInfo:
    """Query MSIX/AppX installation status using read-only Windows APIs without touching WindowsApps ACLs."""
    if os.name != 'nt' or not package_family:
        return MsixPackageInfo(package_family=package_family, installed=False)
    try:
        kernel32 = ctypes.windll.kernel32
        count = ctypes.c_uint32(0)
        buf_len = ctypes.c_uint32(0)
        status = kernel32.GetPackagesByPackageFamily(
            package_family,
            ctypes.byref(count),
            None,
            ctypes.byref(buf_len),
            None,
        )
        if status not in (0, 122) or count.value == 0:
            return MsixPackageInfo(package_family=package_family, installed=False)

        full_name = ''
        version = ''
        install_loc = ''
        if buf_len.value > 0:
            ptrs = (ctypes.c_wchar_p * count.value)()
            buf = ctypes.create_unicode_buffer(buf_len.value)
            status2 = kernel32.GetPackagesByPackageFamily(
                package_family,
                ctypes.byref(count),
                ptrs,
                ctypes.byref(buf_len),
                buf,
            )
            if status2 == 0 and count.value > 0 and ptrs[0]:
                # Pick highest version if multiple package full names exist.
                names = [str(ptrs[i]) for i in range(count.value) if ptrs[i]]
                full_name = sorted(names, reverse=True)[0]
                m = _PKG_VER_RE.search(full_name)
                if m:
                    version = m.group(1)
                # Read package install path (best effort; never fails if ACL-restricted).
                try:
                    path_len = ctypes.c_uint32(0)
                    st_p = kernel32.GetPackagePathByFullName(full_name, ctypes.byref(path_len), None)
                    if st_p == 122 and path_len.value > 0:
                        pbuf = ctypes.create_unicode_buffer(path_len.value)
                        if kernel32.GetPackagePathByFullName(full_name, ctypes.byref(path_len), pbuf) == 0:
                            install_loc = pbuf.value
                except (AttributeError, OSError):
                    pass

        return MsixPackageInfo(
            package_family=package_family,
            package_full_name=full_name,
            version=version,
            install_location=install_loc,
            installed=True,
        )
    except (AttributeError, OSError):
        return MsixPackageInfo(package_family=package_family, installed=False)


def app_execution_alias_dir(local_app: Path | None = None) -> Path:
    base = local_app or Path(os.environ.get('LOCALAPPDATA') or (Path.home() / 'AppData/Local'))
    return base / 'Microsoft' / 'WindowsApps'


def find_app_execution_alias(commands: tuple[str, ...], local_app: Path | None = None) -> Path | None:
    alias_dir = app_execution_alias_dir(local_app)
    if not alias_dir.is_dir():
        return None
    for cmd in commands:
        name = cmd if cmd.lower().endswith('.exe') else f'{cmd}.exe'
        cand = alias_dir / name
        try:
            # WindowsApps execution aliases are reparse points that may report size 0;
            # os.path.exists / is_file confirms the alias entry exists.
            if cand.exists():
                return cand
        except OSError:
            continue
    return None
