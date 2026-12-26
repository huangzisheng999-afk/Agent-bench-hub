"""Single-pass read-only Windows registry indexing for Uninstall, App Paths, and PATH."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Any


@dataclass(frozen=True)
class UninstallEntry:
    display_name: str
    display_version: str = ''
    publisher: str = ''
    install_location: str = ''
    display_icon: str = ''
    uninstall_string: str = ''
    hive: str = ''  # HKCU | HKLM64 | HKLM32


@dataclass(frozen=True)
class AppPathEntry:
    exe_name: str
    executable: str
    aux_path: str = ''
    hive: str = ''  # HKCU | HKLM


@dataclass
class RegistryIndex:
    uninstall: list[UninstallEntry] = field(default_factory=list)
    app_paths: dict[str, list[AppPathEntry]] = field(default_factory=dict)
    user_path: list[str] = field(default_factory=list)
    system_path: list[str] = field(default_factory=list)


def clean_registry_path(raw: str) -> Path | None:
    """Safely parse a Windows registry path (DisplayIcon / UninstallString / InstallLocation)."""
    text = str(raw or '').strip()
    if not text:
        return None
    # Strip trailing ",0" / ",-101" icon index.
    text = re.sub(r',\s*-?\d+$', '', text).strip()
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            text = text[1:end]
    else:
        m = re.match(r'^(.+?\.(?:exe|ico|cmd|bat|ps1))\b', text, re.IGNORECASE)
        if m:
            text = m.group(1)
    text = os.path.expandvars(text.strip())
    if not text or text.startswith('\\\\') or text.startswith('//'):
        return None
    try:
        return Path(text)
    except OSError:
        return None


def _read_path_value(hive: Any, subkey: str) -> list[str]:
    if os.name != 'nt':
        return []
    try:
        import winreg
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as reg_key:
            raw, _ = winreg.QueryValueEx(reg_key, 'Path')
    except OSError:
        return []
    if not isinstance(raw, str) or not raw.strip():
        return []
    out: list[str] = []
    for item in raw.split(os.pathsep):
        cleaned = os.path.expandvars(item.strip().strip('"'))
        if cleaned:
            out.append(cleaned)
    return out


def read_user_and_system_paths() -> tuple[list[str], list[str]]:
    if os.name != 'nt':
        return [], []
    try:
        import winreg
    except ImportError:
        return [], []
    user_p = _read_path_value(winreg.HKEY_CURRENT_USER, r'Environment')
    sys_p = _read_path_value(
        winreg.HKEY_LOCAL_MACHINE,
        r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment',
    )
    return user_p, sys_p


def scan_uninstall_registry() -> list[UninstallEntry]:
    if os.name != 'nt':
        return []
    try:
        import winreg
    except ImportError:
        return []
    entries: list[UninstallEntry] = []
    seen_keys: set[tuple[str, str, str]] = set()
    wow64_64 = getattr(winreg, 'KEY_WOW64_64KEY', 0)
    wow64_32 = getattr(winreg, 'KEY_WOW64_32KEY', 0)
    roots = (
        ('HKCU', winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall', winreg.KEY_READ),
        ('HKLM64', winreg.HKEY_LOCAL_MACHINE, r'Software\Microsoft\Windows\CurrentVersion\Uninstall', winreg.KEY_READ | wow64_64),
        ('HKLM32', winreg.HKEY_LOCAL_MACHINE, r'Software\Microsoft\Windows\CurrentVersion\Uninstall', winreg.KEY_READ | wow64_32),
        ('HKLM32', winreg.HKEY_LOCAL_MACHINE, r'Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall', winreg.KEY_READ),
    )
    for hive_label, hive, subkey, access in roots:
        try:
            with winreg.OpenKey(hive, subkey, 0, access) as root:
                count = winreg.QueryInfoKey(root)[0]
                for idx in range(count):
                    try:
                        name = winreg.EnumKey(root, idx)
                        with winreg.OpenKey(root, name, 0, access) as item:
                            rec: dict[str, str] = {}
                            for field_name in (
                                'DisplayName', 'DisplayVersion', 'Publisher',
                                'InstallLocation', 'DisplayIcon', 'UninstallString',
                            ):
                                try:
                                    val, _ = winreg.QueryValueEx(item, field_name)
                                    if isinstance(val, str) and val.strip():
                                        rec[field_name] = val.strip()
                                except OSError:
                                    pass
                            dname = rec.get('DisplayName', '')
                            if not dname:
                                continue
                            dedup = (dname.lower(), rec.get('InstallLocation', '').lower(), rec.get('DisplayIcon', '').lower())
                            if dedup in seen_keys:
                                continue
                            seen_keys.add(dedup)
                            entries.append(UninstallEntry(
                                display_name=dname,
                                display_version=rec.get('DisplayVersion', ''),
                                publisher=rec.get('Publisher', ''),
                                install_location=rec.get('InstallLocation', ''),
                                display_icon=rec.get('DisplayIcon', ''),
                                uninstall_string=rec.get('UninstallString', ''),
                                hive=hive_label,
                            ))
                    except OSError:
                        continue
        except OSError:
            continue
    return entries


def scan_app_paths_registry() -> dict[str, list[AppPathEntry]]:
    if os.name != 'nt':
        return {}
    try:
        import winreg
    except ImportError:
        return {}
    found: dict[str, list[AppPathEntry]] = {}
    roots = (
        ('HKCU', winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\App Paths'),
        ('HKLM', winreg.HKEY_LOCAL_MACHINE, r'Software\Microsoft\Windows\CurrentVersion\App Paths'),
    )
    for hive_label, hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as root:
                count = winreg.QueryInfoKey(root)[0]
                for idx in range(count):
                    try:
                        exe_key = winreg.EnumKey(root, idx)
                        with winreg.OpenKey(root, exe_key, 0, winreg.KEY_READ) as item:
                            try:
                                exe_val, _ = winreg.QueryValueEx(item, '')
                            except OSError:
                                exe_val = ''
                            try:
                                aux_val, _ = winreg.QueryValueEx(item, 'Path')
                            except OSError:
                                aux_val = ''
                            exe_p = clean_registry_path(str(exe_val or ''))
                            if exe_p:
                                key_low = exe_key.strip().lower()
                                found.setdefault(key_low, []).append(AppPathEntry(
                                    exe_name=exe_key.strip(),
                                    executable=str(exe_p),
                                    aux_path=os.path.expandvars(str(aux_val or '').strip()),
                                    hive=hive_label,
                                ))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def build_registry_index(*, include_uninstall: bool = True, include_path: bool = True) -> RegistryIndex:
    idx = RegistryIndex()
    if include_uninstall:
        idx.uninstall = scan_uninstall_registry()
        idx.app_paths = scan_app_paths_registry()
    if include_path:
        idx.user_path, idx.system_path = read_user_and_system_paths()
    return idx
