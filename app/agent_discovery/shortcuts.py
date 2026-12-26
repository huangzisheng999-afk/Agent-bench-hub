"""Read-only Windows Shell Link (.lnk) binary parser and Desktop / Start Menu shortcut indexer.

Never executes shortcuts, never invokes PowerShell/COM per file, never treats IconLocation as TargetPath,
and properly resolves Windows Known Folders (including OneDrive-redirected Desktops).
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import re
import struct
from typing import Iterable

from .validation import is_installer_or_uninstaller_name, is_unc_path


_LNK_MAGIC = b'\x4c\x00\x00\x00'
_LNK_CLSID = b'\x01\x14\x02\x00\x00\x00\x00\x00\xc0\x00\x00\x00\x00\x00\x00\x46'

# LinkFlags bitmask (MS-SHLLINK 2.1.1)
_HAS_LINK_TARGET_ID_LIST = 0x00000001
_HAS_LINK_INFO = 0x00000002
_HAS_NAME = 0x00000004
_HAS_RELATIVE_PATH = 0x00000008
_HAS_WORKING_DIR = 0x00000010
_HAS_ARGUMENTS = 0x00000020
_HAS_ICON_LOCATION = 0x00000040
_IS_UNICODE = 0x00000080

# ExtraData signature for EnvironmentVariableDataBlock (MS-SHLLINK 2.5.4)
_SIG_ENV_VAR_BLOCK = 0xA0000001

_SQUIRREL_PROCESS_START_RE = re.compile(
    r'--processStart(?:=|\s+)(?:"([^"]+?\.exe)"|\'([^\']+?\.exe)\'|([^\s"\']+?\.exe))',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ShortcutRecord:
    lnk_path: Path
    source: str  # shortcut_desktop | shortcut_start_menu
    name: str
    target_path: str = ''
    working_dir: str = ''
    arguments: str = ''
    icon_location: str = ''
    resolved_exe: Path | None = None
    broken: bool = False
    issue: str = ''


def _read_cstr_mbcs(data: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(data):
        return ''
    end = data.find(b'\x00', offset)
    if end < 0:
        end = len(data)
    raw = data[offset:end]
    for enc in ('mbcs', 'utf-8', 'latin-1'):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return ''


def _read_cstr_utf16(data: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(data):
        return ''
    pos = offset
    while pos + 1 < len(data):
        if data[pos] == 0 and data[pos + 1] == 0:
            break
        pos += 2
    return data[offset:pos].decode('utf-16-le', errors='ignore')


def _read_counted_string(data: bytes, offset: int, is_unicode: bool) -> tuple[str, int]:
    if offset + 2 > len(data):
        return '', len(data)
    count = struct.unpack_from('<H', data, offset)[0]
    offset += 2
    byte_len = count * 2 if is_unicode else count
    if offset + byte_len > len(data):
        byte_len = max(0, len(data) - offset)
    raw = data[offset:offset + byte_len]
    if is_unicode:
        text = raw.decode('utf-16-le', errors='ignore')
    else:
        try:
            text = raw.decode('mbcs', errors='ignore')
        except Exception:
            text = raw.decode('latin-1', errors='ignore')
    return text, offset + byte_len


def _resolve_squirrel_launcher(target: Path, arguments: str, working_dir: str) -> Path | None:
    """Resolve Squirrel/Electron Update.exe --processStart App.exe to the actual app EXE."""
    if target.name.lower() != 'update.exe':
        return None
    m = _SQUIRREL_PROCESS_START_RE.search(arguments or '')
    if not m:
        return None
    exe_name = next((g for g in m.groups() if g), '').strip()
    if not exe_name:
        return None
    base_dir = target.parent
    # Direct sibling or working_dir
    for d in (Path(working_dir) if working_dir else None, base_dir):
        if d and (d / exe_name).is_file():
            return d / exe_name
    # Highest app-* version folder
    try:
        app_dirs = sorted(
            [p for p in base_dir.glob('app-*') if p.is_dir()],
            key=lambda p: p.name,
            reverse=True,
        )
        for ad in app_dirs:
            cand = ad / exe_name
            if cand.is_file():
                return cand
    except OSError:
        pass
    return None


def parse_lnk_file(lnk_path: Path, source: str = 'shortcut_desktop') -> ShortcutRecord:
    """Parse a Windows .lnk binary file strictly per MS-SHLLINK without executing anything."""
    name = lnk_path.stem
    try:
        data = lnk_path.read_bytes()
    except OSError as exc:
        return ShortcutRecord(lnk_path=lnk_path, source=source, name=name, broken=True, issue=f'read_error:{exc}')

    if len(data) < 76 or data[:4] != _LNK_MAGIC or data[4:20] != _LNK_CLSID:
        return ShortcutRecord(lnk_path=lnk_path, source=source, name=name, broken=True, issue='invalid_lnk_header')

    flags = struct.unpack_from('<I', data, 20)[0]
    is_unicode = bool(flags & _IS_UNICODE)
    pos = 76

    # 1. Skip LinkTargetIDList
    if flags & _HAS_LINK_TARGET_ID_LIST:
        if pos + 2 > len(data):
            return ShortcutRecord(lnk_path=lnk_path, source=source, name=name, broken=True, issue='truncated_idlist')
        idlist_size = struct.unpack_from('<H', data, pos)[0]
        pos += 2 + idlist_size

    # 2. Parse LinkInfo (LocalBasePath + CommonPathSuffix)
    local_base_path = ''
    common_suffix = ''
    if flags & _HAS_LINK_INFO and pos + 4 <= len(data):
        info_size = struct.unpack_from('<I', data, pos)[0]
        if info_size >= 28 and pos + info_size <= len(data):
            info = data[pos:pos + info_size]
            header_size = struct.unpack_from('<I', info, 4)[0]
            info_flags = struct.unpack_from('<I', info, 8)[0]
            local_off = struct.unpack_from('<I', info, 16)[0]
            common_off = struct.unpack_from('<I', info, 24)[0]
            if info_flags & 0x00000001:  # VolumeIDAndLocalBasePath
                if header_size >= 0x24 and len(info) >= 36:
                    u_local_off = struct.unpack_from('<I', info, 28)[0]
                    u_common_off = struct.unpack_from('<I', info, 32)[0]
                    if u_local_off:
                        local_base_path = _read_cstr_utf16(info, u_local_off)
                    if u_common_off:
                        common_suffix = _read_cstr_utf16(info, u_common_off)
                if not local_base_path and local_off:
                    local_base_path = _read_cstr_mbcs(info, local_off)
                if not common_suffix and common_off:
                    common_suffix = _read_cstr_mbcs(info, common_off)
        pos += max(4, info_size)

    # 3. Parse StringData in strict MS-SHLLINK order
    _desc = ''
    rel_path = ''
    working_dir = ''
    arguments = ''
    icon_location = ''
    if flags & _HAS_NAME:
        _desc, pos = _read_counted_string(data, pos, is_unicode)
    if flags & _HAS_RELATIVE_PATH:
        rel_path, pos = _read_counted_string(data, pos, is_unicode)
    if flags & _HAS_WORKING_DIR:
        working_dir, pos = _read_counted_string(data, pos, is_unicode)
    if flags & _HAS_ARGUMENTS:
        arguments, pos = _read_counted_string(data, pos, is_unicode)
    if flags & _HAS_ICON_LOCATION:
        icon_location, pos = _read_counted_string(data, pos, is_unicode)

    # 4. Parse ExtraData blocks (specifically EnvironmentVariableDataBlock for %ENV% targets)
    env_target = ''
    while pos + 4 <= len(data):
        blk_size = struct.unpack_from('<I', data, pos)[0]
        if blk_size < 4 or pos + blk_size > len(data):
            break
        if blk_size >= 8:
            sig = struct.unpack_from('<I', data, pos + 4)[0]
            if sig == _SIG_ENV_VAR_BLOCK and blk_size >= 788:
                u_target = _read_cstr_utf16(data, pos + 268)
                a_target = _read_cstr_mbcs(data, pos + 8)
                env_target = u_target or a_target
        pos += blk_size

    # Assemble candidate target path (NEVER using icon_location as target!)
    raw_target = ''
    if local_base_path:
        raw_target = os.path.join(local_base_path, common_suffix) if common_suffix else local_base_path
    elif env_target:
        raw_target = env_target
    elif rel_path:
        raw_target = rel_path

    raw_target = raw_target.strip()
    if not raw_target:
        return ShortcutRecord(
            lnk_path=lnk_path, source=source, name=name,
            working_dir=working_dir, arguments=arguments, icon_location=icon_location,
            broken=True, issue='empty_target',
        )

    expanded = os.path.expandvars(raw_target)
    if is_unc_path(expanded):
        return ShortcutRecord(
            lnk_path=lnk_path, source=source, name=name,
            target_path=expanded, working_dir=working_dir, arguments=arguments,
            icon_location=icon_location, broken=True, issue='unc_network_target_skipped',
        )

    cand = Path(expanded)
    if not cand.is_absolute():
        cand = (lnk_path.parent / cand).resolve()

    expanded_wd = os.path.expandvars(working_dir.strip()) if working_dir else ''

    # Handle Squirrel Update.exe --processStart App.exe
    if cand.name.lower() == 'update.exe' and cand.is_file():
        real_app = _resolve_squirrel_launcher(cand, arguments, expanded_wd)
        if real_app and real_app.is_file():
            return ShortcutRecord(
                lnk_path=lnk_path, source=source, name=name,
                target_path=str(cand), working_dir=expanded_wd, arguments=arguments,
                icon_location=icon_location, resolved_exe=real_app, broken=False,
            )
        return ShortcutRecord(
            lnk_path=lnk_path, source=source, name=name,
            target_path=str(cand), working_dir=expanded_wd, arguments=arguments,
            icon_location=icon_location, broken=True, issue='squirrel_updater_unresolved',
        )

    if not cand.is_file():
        return ShortcutRecord(
            lnk_path=lnk_path, source=source, name=name,
            target_path=str(cand), working_dir=expanded_wd, arguments=arguments,
            icon_location=icon_location, broken=True, issue='target_missing',
        )

    if is_installer_or_uninstaller_name(cand):
        return ShortcutRecord(
            lnk_path=lnk_path, source=source, name=name,
            target_path=str(cand), working_dir=expanded_wd, arguments=arguments,
            icon_location=icon_location, broken=True, issue='target_is_installer_or_uninstaller',
        )

    return ShortcutRecord(
        lnk_path=lnk_path, source=source, name=name,
        target_path=str(cand), working_dir=expanded_wd, arguments=arguments,
        icon_location=icon_location, resolved_exe=cand, broken=False,
    )


def _known_folder_path(guid_str: str) -> Path | None:
    """Resolve Windows Known Folder via SHGetKnownFolderPath (supports OneDrive/redirected Desktop)."""
    if os.name != 'nt':
        return None
    try:
        import uuid

        class GUID(ctypes.Structure):
            _fields_ = [
                ('Data1', ctypes.c_uint32),
                ('Data2', ctypes.c_uint16),
                ('Data3', ctypes.c_uint16),
                ('Data4', ctypes.c_ubyte * 8),
            ]

        u = uuid.UUID(guid_str)
        g = GUID()
        g.Data1 = u.time_low
        g.Data2 = u.time_mid
        g.Data3 = u.time_hi_version
        for i, b in enumerate(u.bytes[8:]):
            g.Data4[i] = b
        ptr = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(ptr))
        if hr == 0 and ptr.value:
            val = Path(ptr.value)
            try:
                ctypes.windll.ole32.CoTaskMemFree(ptr)
            except Exception:
                pass
            return val
    except Exception:
        return None
    return None


def desktop_shortcut_dirs(home: Path | None = None, *, use_known_folders: bool = True) -> list[Path]:
    base = home or Path.home()
    dirs: list[Path] = []
    if use_known_folders and os.name == 'nt':
        for guid in (
            '{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}',  # FOLDERID_Desktop (supports OneDrive redirection)
            '{C4AA340D-F20F-4863-AFEF-F87EF2E6BA25}',  # FOLDERID_PublicDesktop
        ):
            p = _known_folder_path(guid)
            if p and p.is_dir():
                dirs.append(p)
    # Also check standard user/public desktop + OneDrive desktop fallback
    for cand in (
        base / 'Desktop',
        base / 'OneDrive' / 'Desktop',
        base / 'OneDrive' / '桌面',
    ):
        if cand.is_dir():
            dirs.append(cand)
    public_env = os.environ.get('PUBLIC')
    if public_env:
        pub_desk = Path(public_env) / 'Desktop'
        if pub_desk.is_dir():
            dirs.append(pub_desk)
    return _dedup_dirs(dirs)


def start_menu_shortcut_dirs(
    home: Path | None = None,
    roaming: Path | None = None,
    program_data: Path | None = None,
) -> list[Path]:
    base = home or Path.home()
    roam = roaming or Path(os.environ.get('APPDATA') or (base / 'AppData/Roaming'))
    pdata = program_data or Path(os.environ.get('ProgramData') or r'C:\ProgramData')
    dirs = [
        roam / 'Microsoft' / 'Windows' / 'Start Menu',
        roam / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs',
        pdata / 'Microsoft' / 'Windows' / 'Start Menu',
        pdata / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs',
    ]
    return _dedup_dirs([d for d in dirs if d.is_dir()])


def _dedup_dirs(dirs: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        try:
            key = os.path.normcase(os.path.realpath(str(d)))
        except OSError:
            key = os.path.normcase(str(d))
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def scan_shortcuts_in_dirs(
    dirs: Iterable[Path],
    *,
    source: str,
    max_depth: int = 3,
    max_files: int = 800,
) -> list[ShortcutRecord]:
    """Single-pass bounded scan of .lnk files inside given directories."""
    records: list[ShortcutRecord] = []
    visited_dirs: set[str] = set()
    seen_lnks: set[str] = set()

    def _walk(folder: Path, depth: int) -> None:
        if len(records) >= max_files or depth > max_depth:
            return
        try:
            real_dir = os.path.normcase(os.path.realpath(str(folder)))
        except OSError:
            return
        if real_dir in visited_dirs:
            return
        visited_dirs.add(real_dir)
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    if len(records) >= max_files:
                        return
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth < max_depth:
                                _walk(Path(entry.path), depth + 1)
                        elif entry.is_file(follow_symlinks=True) and entry.name.lower().endswith('.lnk'):
                            norm_lnk = os.path.normcase(entry.path)
                            if norm_lnk not in seen_lnks:
                                seen_lnks.add(norm_lnk)
                                records.append(parse_lnk_file(Path(entry.path), source=source))
                    except OSError:
                        continue
        except OSError:
            return

    for d in dirs:
        if d.is_dir():
            _walk(d, 0)
    return records
