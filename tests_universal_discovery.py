"""Comprehensive automated tests for AgentBench 1.1.5 Universal Agent Discovery (Categories A–F)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_discovery.catalog import build_agent_catalog
from agent_discovery.diagnostics import build_diagnostics_report, redact_path
from agent_discovery.models import (
    DiscoveryConfig,
    DiscoverySource,
    ScanDirConfig,
    ValidationStatus,
    load_discovery_config,
    save_discovery_config,
)
from agent_discovery.path_cache import (
    cache_file_path,
    clear_discovery_cache,
    load_discovery_cache,
    save_discovery_cache,
)
from agent_discovery.portable_scan import scan_portable_directories
from agent_discovery.process_discovery import RunningProcessInfo
from agent_discovery.resolver import AgentDiscoveryService, discover_all
from agent_discovery.shortcuts import ShortcutRecord, parse_lnk_file
from agent_discovery.validation import PEVersionInfo as PeMetadata, canonical_path_key
from agent_discovery.windows_packages import MsixPackageInfo
from agent_discovery.windows_registry import RegistryIndex, UninstallEntry


# ---------------------------------------------------------------------------
# Helpers: synthetic files & real binary MS-SHLLINK (.lnk) builder
# ---------------------------------------------------------------------------

def _minimal_pe_bytes(size: int = 512) -> bytes:
    """Build a minimal structurally valid 64-bit Windows PE executable header."""
    e_lfanew = 0x80
    buf = bytearray(max(size, e_lfanew + 4 + 20 + 0x00F0))
    buf[0:2] = b'MZ'
    struct.pack_into('<I', buf, 0x3C, e_lfanew)
    buf[e_lfanew:e_lfanew + 4] = b'PE\x00\x00'
    # COFF FileHeader: Machine=AMD64 (0x8664), NumberOfSections=1, SizeOfOptionalHeader=240, Characteristics=0x0002 (EXECUTABLE_IMAGE)
    struct.pack_into('<HHIIIHH', buf, e_lfanew + 4, 0x8664, 1, 0, 0, 0, 0x00F0, 0x0002)
    # OptionalHeader magic: PE32+ (0x020B)
    struct.pack_into('<H', buf, e_lfanew + 24, 0x020B)
    return bytes(buf)


def _mk_exe(path: Path, size: int = 512) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_minimal_pe_bytes(size))
    return path


def _pe_ok(**kwargs: Any) -> PeMetadata:
    return PeMetadata(is_pe=True, **kwargs)


def _mk_cmd_shim(path: Path, body: str = '@echo off\r\nnode "%~dp0\\cli.js" %*\r\n') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding='utf-8')
    return path


def _build_lnk_bytes(
    *,
    target_path: str,
    working_dir: str = '',
    arguments: str = '',
    icon_location: str = '',
) -> bytes:
    """Build a spec-compliant MS-SHLLINK (.lnk) binary for testing parse_lnk_file()."""
    has_link_info = True
    flags = 0x00000080  # IsUnicode
    if has_link_info:
        flags |= 0x00000002  # HasLinkInfo
    if working_dir:
        flags |= 0x00000010  # HasWorkingDir
    if arguments:
        flags |= 0x00000020  # HasArguments
    if icon_location:
        flags |= 0x00000040  # HasIconLocation

    # 76-byte ShellLinkHeader
    clsid = bytes.fromhex('0114020000000000c000000000000046')
    header = struct.pack('<I', 0x4C) + clsid + struct.pack('<IIQQQIIIIHH', flags, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0)
    header += b'\x00' * (76 - len(header))

    # LinkInfo with Unicode LocalBasePathOffsetUnicode (header size 0x24)
    vol_id = struct.pack('<IIIIB', 17, 3, 0, 16, 0)
    local_ansi = (target_path.encode('mbcs', errors='replace') if os.name == 'nt' else target_path.encode('ascii', errors='replace')) + b'\x00'
    suffix_ansi = b'\x00'
    local_uni = target_path.encode('utf-16le') + b'\x00\x00'
    suffix_uni = b'\x00\x00'

    li_hdr_size = 0x24
    vol_off = li_hdr_size
    local_ansi_off = vol_off + len(vol_id)
    suffix_ansi_off = local_ansi_off + len(local_ansi)
    local_uni_off = suffix_ansi_off + len(suffix_ansi)
    suffix_uni_off = local_uni_off + len(local_uni)
    li_body = vol_id + local_ansi + suffix_ansi + local_uni + suffix_uni
    li_size = li_hdr_size + len(li_body)
    link_info = struct.pack(
        '<IIIIIIIII',
        li_size,
        li_hdr_size,
        0x00000001,  # VolumeIDAndLocalBasePath
        vol_off,
        local_ansi_off,
        0,
        suffix_ansi_off,
        local_uni_off,
        suffix_uni_off,
    ) + li_body

    # StringData (WorkingDir, Arguments, IconLocation in spec order)
    sdata = bytearray()
    for s in (working_dir, arguments, icon_location):
        if s:
            sdata.extend(struct.pack('<H', len(s)))
            sdata.extend(s.encode('utf-16le'))

    # Terminal ExtraData block (size 0)
    return header + link_info + bytes(sdata) + struct.pack('<I', 0)


def _assert_stats_invariants(stats: dict[str, int]) -> None:
    assert stats['installedCount'] == (
        stats['hasDesktopCount'] + stats['hasCliCount'] - stats['bothInstalledCount']
    )
    assert stats['installedCount'] == (
        stats['desktopOnlyCount'] + stats['cliOnlyCount'] + stats['bothInstalledCount']
    )
    assert stats['installedCount'] + stats['notInstalledCount'] == stats['supportedCount']
    assert stats['bothInstalledCount'] <= stats['hasDesktopCount']
    assert stats['bothInstalledCount'] <= stats['hasCliCount']


# ---------------------------------------------------------------------------
# Category A: Desktop Discovery, Shortcuts, PE Validation, Identity Rules
# ---------------------------------------------------------------------------

def test_a1_shortcut_binary_parser_and_squirrel_and_icon_isolation(tmp_path: Path):
    # Real target in Chinese + spaces folder; icon points to unrelated exe
    real_dir = tmp_path / '便携 软件' / 'Cursor App'
    real_exe = _mk_exe(real_dir / 'Cursor.exe')
    fake_icon = _mk_exe(tmp_path / 'icons' / 'unrelated.exe')

    lnk = tmp_path / 'Cursor.lnk'
    lnk.write_bytes(_build_lnk_bytes(
        target_path=str(real_exe),
        working_dir=str(real_dir),
        arguments='--new-window',
        icon_location=str(fake_icon),
    ))
    info = parse_lnk_file(lnk, source=DiscoverySource.SHORTCUT_DESKTOP.value)
    assert info is not None
    assert canonical_path_key(info.target_path) == canonical_path_key(real_exe)
    assert canonical_path_key(info.icon_location) == canonical_path_key(fake_icon)
    assert info.working_dir.lower() == str(real_dir).lower()
    assert '--new-window' in info.arguments

    # Squirrel Update.exe --processStart Cursor.exe resolves to app-*/Cursor.exe
    sq_root = tmp_path / 'SquirrelApp'
    update_exe = _mk_exe(sq_root / 'Update.exe')
    sq_target = _mk_exe(sq_root / 'app-1.2.3' / 'Cursor.exe')
    sq_lnk = tmp_path / 'CursorSquirrel.lnk'
    sq_lnk.write_bytes(_build_lnk_bytes(
        target_path=str(update_exe),
        working_dir=str(sq_root),
        arguments='--processStart Cursor.exe',
    ))
    sq_info = parse_lnk_file(sq_lnk, source=DiscoverySource.SHORTCUT_START_MENU.value)
    assert sq_info is not None
    assert sq_info.resolved_exe is not None
    assert canonical_path_key(sq_info.resolved_exe) == canonical_path_key(sq_target)

    # Corrupted / truncated .lnk never crashes and flags broken=True
    bad_lnk = tmp_path / 'broken.lnk'
    bad_lnk.write_bytes(b'NOT_A_LNK_FILE')
    bad_rec = parse_lnk_file(bad_lnk, source=DiscoverySource.SHORTCUT_DESKTOP.value)
    assert bad_rec is not None and bad_rec.broken is True and bad_rec.resolved_exe is None


def test_a2_registry_msix_shortcut_process_and_config_only_not_installed(tmp_path: Path):
    home = tmp_path / 'home'
    local_app = tmp_path / 'local'
    roaming = tmp_path / 'roaming'
    prog_files = tmp_path / 'ProgramFiles'
    for d in (home, local_app, roaming, prog_files):
        d.mkdir(parents=True, exist_ok=True)

    # Config-only residue for 'kiro' MUST NOT mark installed=True
    (home / '.kiro').mkdir()
    (home / '.kiro' / 'config.json').write_text('{}', encoding='utf-8')

    # Custom-disk install via Uninstall registry for 'cursor'
    cursor_exe = _mk_exe(tmp_path / 'D_Drive' / 'Apps' / 'Cursor' / 'Cursor.exe')
    reg = RegistryIndex(
        uninstall=[
            UninstallEntry(
                display_name='Cursor',
                install_location=str(cursor_exe.parent),
                display_icon=f'"{cursor_exe}",0',
                publisher='Anysphere',
                display_version='0.48.2',
            )
        ]
    )

    # Running process discovery for 'trae-cn'
    trae_exe = _mk_exe(tmp_path / 'E_Drive' / 'Portable' / 'TraeCN' / 'Trae CN.exe')
    procs = [
        RunningProcessInfo(pid=101, exe_name='Trae CN.exe', exe_path=trae_exe),
        RunningProcessInfo(pid=102, exe_name='python.exe', exe_path=_mk_exe(tmp_path / 'python.exe')),
    ]

    # Desktop shortcut discovery for 'qoder'
    qoder_exe = _mk_exe(tmp_path / 'F_Drive' / 'Qoder' / 'Qoder.exe')
    shortcuts = [
        ShortcutRecord(
            lnk_path=home / 'Desktop' / 'Qoder.lnk',
            source=DiscoverySource.SHORTCUT_DESKTOP.value,
            name='Qoder',
            target_path=str(qoder_exe),
            resolved_exe=qoder_exe,
        )
    ]

    # MSIX discovery for 'codex'
    codex_msix_dir = tmp_path / 'WindowsApps' / 'OpenAI.Codex_1.0.0'
    codex_exe = _mk_exe(codex_msix_dir / 'Codex.exe')

    def fake_pkg(family: str) -> MsixPackageInfo:
        if family == 'OpenAI.Codex_2p2nqsd0c76g0':
            return MsixPackageInfo(
                package_family=family,
                installed=True,
                package_full_name='OpenAI.Codex_1.0.0_x64__2p2nqsd0c76g0',
                install_location=str(codex_msix_dir),
            )
        return MsixPackageInfo(package_family=family, installed=False)

    res = discover_all(
        home=home,
        local_app=local_app,
        roaming=roaming,
        program_files=prog_files,
        registry_index=reg,
        shortcuts=shortcuts,
        running_processes=procs,
        process_path='',
        package_check=fake_pkg,
        pe_reader=lambda _p: _pe_ok(),
        use_cache=False,
        save_cache=False,
    )

    _assert_stats_invariants(res.stats)
    assert res.installations['kiro'].installed is False
    assert res.installations['cursor'].has_desktop is True
    assert res.installations['cursor'].desktop_source == DiscoverySource.REGISTRY_UNINSTALL.value
    assert res.installations['cursor'].has_cli is False
    assert res.installations['trae-cn'].has_desktop is True
    assert res.installations['trae-cn'].desktop_source == DiscoverySource.RUNNING_PROCESS.value
    assert res.installations['qoder'].has_desktop is True
    assert res.installations['qoder'].desktop_source == DiscoverySource.SHORTCUT_DESKTOP.value
    assert res.installations['codex'].has_desktop is True
    assert res.installations['codex'].desktop_source == DiscoverySource.MSIX.value
    assert canonical_path_key(res.installations['codex'].desktop_exe) == canonical_path_key(codex_exe)


def test_a3_pe_false_positive_rejection_and_windsurf_devin_and_product_separation(tmp_path: Path):
    home = tmp_path / 'home'
    local_app = tmp_path / 'local'
    roaming = tmp_path / 'roaming'
    prog_files = tmp_path / 'ProgramFiles'
    for d in (home, local_app, roaming, prog_files):
        d.mkdir(parents=True, exist_ok=True)

    scan_root = tmp_path / 'MixedDir'
    # 1. False positive: generic 'Cursor.exe' that is actually an unrelated calculator (contradictory PE)
    fake_cursor = _mk_exe(scan_root / 'FakeApp' / 'Cursor.exe')
    # 2. Installer & 0-byte file must be rejected
    _mk_exe(scan_root / 'CursorSetup.exe')
    zero_exe = scan_root / 'Empty' / 'Qoder.exe'
    zero_exe.parent.mkdir(parents=True, exist_ok=True)
    zero_exe.write_bytes(b'')
    # 3. Windsurf rebranded to Devin Desktop (Programs\Devin\Devin.exe)
    devin_exe = _mk_exe(local_app / 'Programs' / 'Devin' / 'Devin.exe')
    # 4. Separate WorkBuddy vs WorkBuddy-AI vs CodeBuddy
    wb_exe = _mk_exe(scan_root / 'WorkBuddy' / 'WorkBuddy.exe')
    wbai_exe = _mk_exe(scan_root / 'WorkBuddyAI' / 'WorkBuddy-AI.exe')

    def fake_pe(p: Path) -> PeMetadata:
        k = canonical_path_key(p)
        if k == canonical_path_key(fake_cursor):
            return _pe_ok(product_name='Super Calculator', company_name='RandomSoft', file_description='Calculator')
        if k == canonical_path_key(devin_exe):
            return _pe_ok(product_name='Devin Desktop', company_name='Cognition', product_version='2.0.1')
        if k == canonical_path_key(wb_exe):
            return _pe_ok(product_name='WorkBuddy', company_name='Tencent', product_version='1.4.0')
        if k == canonical_path_key(wbai_exe):
            return _pe_ok(product_name='WorkBuddy AI', company_name='WorkBuddy AI', product_version='1.1.0')
        return _pe_ok()

    cfg = DiscoveryConfig(scan_dirs=[ScanDirConfig(path=str(scan_root), enabled=True, max_depth=3)])
    res = discover_all(
        home=home,
        local_app=local_app,
        roaming=roaming,
        program_files=prog_files,
        config=cfg,
        registry_index=RegistryIndex(),
        shortcuts=[],
        running_processes=[],
        process_path='',
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=fake_pe,
        use_cache=False,
        save_cache=False,
    )

    assert res.installations['cursor'].installed is False
    assert res.installations['qoder'].installed is False
    assert res.installations['windsurf'].has_desktop is True
    assert res.installations['windsurf'].display_name == 'Devin Desktop'
    assert canonical_path_key(res.installations['windsurf'].desktop_exe) == canonical_path_key(devin_exe)
    assert res.installations['workbuddy'].has_desktop is True
    assert res.installations['workbuddy-ai'].has_desktop is True
    assert res.installations['codebuddy'].installed is False
    assert canonical_path_key(res.installations['workbuddy'].desktop_exe) != canonical_path_key(res.installations['workbuddy-ai'].desktop_exe)


def test_a4_invalid_manual_path_protection(tmp_path: Path):
    home = tmp_path / 'home'
    home.mkdir()
    missing_desk = str(tmp_path / 'deleted' / 'Cursor.exe')
    missing_cli = str(tmp_path / 'deleted' / 'codex.cmd')
    cfg = DiscoveryConfig(
        manual_desktop_paths={'cursor': missing_desk},
        manual_cli_paths={'codex': missing_cli},
    )
    res = discover_all(
        home=home,
        local_app=tmp_path / 'local',
        roaming=tmp_path / 'roaming',
        program_files=tmp_path / 'pf',
        config=cfg,
        registry_index=RegistryIndex(),
        shortcuts=[],
        running_processes=[],
        process_path='',
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(),
        use_cache=False,
        save_cache=False,
    )
    assert res.installations['cursor'].has_desktop is False
    assert res.installations['cursor'].desktop_status == ValidationStatus.PATH_INVALID.value
    assert res.installations['cursor'].manual_invalid['desktop'] is True
    assert any(i.code == 'manual_desktop_path_invalid' for i in res.installations['cursor'].discovery_issues)

    assert res.installations['codex'].has_cli is False
    assert res.installations['codex'].cli_status == ValidationStatus.PATH_INVALID.value
    assert res.installations['codex'].manual_invalid['cli'] is True


# ---------------------------------------------------------------------------
# Category B: CLI Discovery, PATH Drift, Bundled CLI, Missing Runtime
# ---------------------------------------------------------------------------

def test_b1_cli_path_sources_drift_bundled_and_missing_runtime(tmp_path: Path):
    home = tmp_path / 'home'
    local_app = tmp_path / 'local'
    roaming = tmp_path / 'roaming'
    prog_files = tmp_path / 'pf'
    for d in (home, local_app, roaming, prog_files):
        d.mkdir(parents=True, exist_ok=True)

    # User registry PATH has gemini.cmd -> gemini.js (requires node, which is MISSING in this test!)
    user_bin = tmp_path / 'user_bin'
    gemini_cmd = _mk_cmd_shim(user_bin / 'gemini.cmd', '@echo off\r\nnode "%~dp0\\gemini.js" %*\r\n')
    (user_bin / 'gemini.js').write_text('console.log(1);', encoding='utf-8')

    # System registry PATH has codex.exe (standalone native binary, no runtime needed)
    sys_bin = tmp_path / 'sys_bin'
    codex_cli = _mk_exe(sys_bin / 'codex.exe')

    # Portable WorkBuddy desktop + bundled CLI inside desktop_exe.parent
    port_root = tmp_path / 'PortableTools'
    wb_desk = _mk_exe(port_root / 'WorkBuddy' / 'WorkBuddy.exe')
    wb_bundled_cli = _mk_exe(port_root / 'WorkBuddy' / 'resources' / 'app.asar.unpacked' / 'cli' / 'bin' / 'codebuddy.exe')

    reg = RegistryIndex(user_path=[str(user_bin)], system_path=[str(sys_bin)])
    cfg = DiscoveryConfig(scan_dirs=[ScanDirConfig(path=str(port_root), enabled=True, max_depth=3)])

    res = discover_all(
        home=home,
        local_app=local_app,
        roaming=roaming,
        program_files=prog_files,
        config=cfg,
        registry_index=reg,
        shortcuts=[],
        running_processes=[],
        process_path='',  # Empty process PATH while user/sys registry PATH has dirs -> PATH drift!
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(),
        use_cache=False,
        save_cache=False,
    )

    _assert_stats_invariants(res.stats)
    assert res.path_drift_warning != ''

    # Gemini CLI found from user registry PATH, flagged missing_runtime (node not present)
    gem = res.installations['gemini']
    assert gem.has_cli is True
    assert gem.has_desktop is False
    assert gem.cli_source == DiscoverySource.REGISTRY_USER_PATH.value
    assert gem.cli_status == ValidationStatus.MISSING_RUNTIME.value
    assert gem.cli_runtime_required.lower().startswith('node')
    assert gem.cli_runtime_available is False
    assert canonical_path_key(gem.cli_exe) == canonical_path_key(gemini_cmd)

    # Codex CLI found from system registry PATH, verified
    cdx = res.installations['codex']
    assert cdx.has_cli is True
    assert cdx.has_desktop is False
    assert cdx.cli_source == DiscoverySource.REGISTRY_SYSTEM_PATH.value
    assert cdx.cli_status == ValidationStatus.VERIFIED.value
    assert canonical_path_key(cdx.cli_exe) == canonical_path_key(codex_cli)

    # WorkBuddy portable desktop + bundled CLI resolved relative to actual portable desktop_exe.parent
    wb = res.installations['workbuddy']
    assert wb.has_desktop is True
    assert wb.has_cli is True
    assert wb.cli_source == DiscoverySource.BUNDLED_CLI.value
    assert canonical_path_key(wb.desktop_exe) == canonical_path_key(wb_desk)
    assert canonical_path_key(wb.cli_exe) == canonical_path_key(wb_bundled_cli)


# ---------------------------------------------------------------------------
# Category C: Portable Directory Scan (17 Portable Desktops, Depth, Cancel, Offline)
# ---------------------------------------------------------------------------

def test_c1_17_portable_desktop_agents_discovered_without_junctions_or_path(tmp_path: Path):
    home = tmp_path / 'home'
    home.mkdir()
    portable_dir = tmp_path / 'MyPortableAgents'

    # The 17 portable desktop agents from the real-world A/B/C experiment
    seventeen = {
        'cursor': 'Cursor/Cursor.exe',
        'dsh-tauri': 'dsh-tauri/DSH Tauri.exe',
        'phanthy': 'Phanthy/PhanthyWork.exe',
        'step': 'Step/StepCode.exe',
        'yan-agent': 'YanAgent/Yan Agent.exe',
        'workbuddy': 'WorkBuddy/WorkBuddy.exe',
        'workbuddy-ai': 'WorkBuddyAI/WorkBuddyAI.exe',
        'zcode': 'ZCode/ZCode.exe',
        'antigravity': 'Antigravity/Antigravity.exe',
        'dsh': 'DSH/DSH Desktop.exe',
        'gemini': 'Gemini/Gemini.exe',
        'kimi': 'Kimi/Kimi Code.exe',
        'minimax': 'MiniMax/MiniMax Code.exe',
        'opencode': 'OpenCode/OpenCode.exe',
        'pi': 'Pi/Pi Agent Desktop.exe',
        'qoder': 'Qoder/Qoder.exe',
        'trae-cn': 'TraeCN/Trae CN.exe',
    }
    for rel in seventeen.values():
        _mk_exe(portable_dir / rel)

    # Also place noise inside node_modules which must be ignored
    _mk_exe(portable_dir / 'node_modules' / 'fake' / 'Claude.exe')

    cfg = DiscoveryConfig(scan_dirs=[
        ScanDirConfig(path=str(portable_dir), enabled=True, max_depth=3),
        ScanDirConfig(path=str(tmp_path / 'NonExistentDriveDir'), enabled=True, max_depth=3),
    ])
    res = discover_all(
        home=home,
        local_app=tmp_path / 'local',
        roaming=tmp_path / 'roaming',
        program_files=tmp_path / 'pf',
        config=cfg,
        registry_index=RegistryIndex(),
        shortcuts=[],
        running_processes=[],
        process_path='',
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(),
        use_cache=False,
        save_cache=False,
    )

    _assert_stats_invariants(res.stats)
    for aid in seventeen:
        inst = res.installations[aid]
        assert inst.has_desktop is True, f'{aid} portable desktop not discovered'
        assert inst.desktop_source == DiscoverySource.CUSTOM_SCAN_DIR.value
        assert inst.portable_installation is True
    # Excluded node_modules must NOT trigger claude
    assert res.installations['claude'].installed is False
    # Offline / missing scan dir reported cleanly
    offline_rep = [r for r in res.scan_dir_results if 'NonExistentDriveDir' in r['path']]
    assert offline_rep and offline_rep[0]['status'] in ('missing', 'offline')


def test_c2_portable_scan_depth_and_cancellation(tmp_path: Path):
    deep_exe = _mk_exe(tmp_path / 'a' / 'b' / 'c' / 'd' / 'e' / 'Cursor.exe')
    catalog = build_agent_catalog()
    # max_depth=2 should NOT reach depth 5
    summary = scan_portable_directories(
        [ScanDirConfig(path=str(tmp_path), enabled=True, max_depth=2)],
        catalog,
        pe_reader=lambda _p: _pe_ok(),
    )
    assert all(canonical_path_key(m.path) != canonical_path_key(deep_exe) for m in summary.matches)

    # Pre-set cancel_event stops immediately
    ev = threading.Event()
    ev.set()
    cancelled = scan_portable_directories(
        [ScanDirConfig(path=str(tmp_path), enabled=True, max_depth=6)],
        catalog,
        cancel_event=ev,
        pe_reader=lambda _p: _pe_ok(),
    )
    assert cancelled.cancelled is True


# ---------------------------------------------------------------------------
# Category D: Atomic Cache, Stale File Invalidation, Corruption Recovery
# ---------------------------------------------------------------------------

def test_d1_cache_hit_invalidation_corruption_and_clear(tmp_path: Path):
    home = tmp_path / 'home'
    home.mkdir()
    cursor_exe = _mk_exe(tmp_path / 'Portable' / 'Cursor' / 'Cursor.exe')
    cfg = DiscoveryConfig(scan_dirs=[ScanDirConfig(path=str(tmp_path / 'Portable'), enabled=True, max_depth=3)])

    # Pass 1: save cache
    res1 = discover_all(
        home=home,
        local_app=tmp_path / 'local',
        roaming=tmp_path / 'roaming',
        program_files=tmp_path / 'pf',
        config=cfg,
        registry_index=RegistryIndex(),
        shortcuts=[],
        running_processes=[],
        process_path='',
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(),
        use_cache=True,
        save_cache=True,
    )
    assert res1.installations['cursor'].has_desktop is True
    assert cache_file_path(home).is_file()

    # Pass 2: remove scan_dir, rely on history_cache -> still found because file exists on disk!
    res2 = discover_all(
        home=home,
        local_app=tmp_path / 'local',
        roaming=tmp_path / 'roaming',
        program_files=tmp_path / 'pf',
        config=DiscoveryConfig(),
        registry_index=RegistryIndex(),
        shortcuts=[],
        running_processes=[],
        process_path='',
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(),
        use_cache=True,
        save_cache=True,
    )
    assert res2.installations['cursor'].has_desktop is True
    assert res2.installations['cursor'].desktop_source == DiscoverySource.HISTORY_CACHE.value
    assert res2.cache_hits >= 1

    # Pass 3: delete the actual file -> cache MUST NOT report installed!
    cursor_exe.unlink()
    res3 = discover_all(
        home=home,
        local_app=tmp_path / 'local',
        roaming=tmp_path / 'roaming',
        program_files=tmp_path / 'pf',
        config=DiscoveryConfig(),
        registry_index=RegistryIndex(),
        shortcuts=[],
        running_processes=[],
        process_path='',
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(),
        use_cache=True,
        save_cache=True,
    )
    assert res3.installations['cursor'].has_desktop is False

    # Corrupted cache JSON recovers cleanly
    cache_file_path(home).write_text('{corrupted json!!!', encoding='utf-8')
    assert load_discovery_cache(home) == {}
    assert clear_discovery_cache(home) is True
    assert not cache_file_path(home).exists()


# ---------------------------------------------------------------------------
# Category E: Diagnostics Redaction, Backend REST APIs, Frontend Markup
# ---------------------------------------------------------------------------

def test_e1_diagnostics_privacy_redaction(tmp_path: Path):
    fake_home = tmp_path / 'Users' / 'SecretUser'
    fake_home.mkdir(parents=True)
    exe = _mk_exe(fake_home / 'Apps' / 'Cursor.exe')
    cfg = DiscoveryConfig(manual_desktop_paths={'cursor': str(exe)})
    res = discover_all(
        home=fake_home,
        local_app=fake_home / 'AppData' / 'Local',
        roaming=fake_home / 'AppData' / 'Roaming',
        program_files=tmp_path / 'pf',
        config=cfg,
        registry_index=RegistryIndex(),
        shortcuts=[],
        running_processes=[],
        process_path='',
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(),
        use_cache=False,
        save_cache=False,
    )
    redacted = build_diagnostics_report(res, cfg, include_raw_paths=False, home=fake_home)
    raw = build_diagnostics_report(res, cfg, include_raw_paths=True, home=fake_home)

    assert redacted['redacted'] is True
    assert 'SecretUser' not in json.dumps(redacted, ensure_ascii=False)
    assert '%USERPROFILE%' in json.dumps(redacted, ensure_ascii=False)
    assert raw['redacted'] is False
    assert 'SecretUser' in json.dumps(raw, ensure_ascii=False)


def test_e2_backend_discovery_api_endpoints_and_frontend_assets(tmp_path: Path, monkeypatch):
    import backend_server as BS

    svc = AgentDiscoveryService(home=tmp_path)
    monkeypatch.setattr('agent_registry.get_discovery_service', lambda: svc)

    state = BS.BenchBackendState(
        use_live_host=False,
        initial_season='spring',
        initial_weather='clear-day',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    try:
        with TestClient(BS.create_app(state)) as client:
            r_state = client.get('/api/discovery/state')
            assert r_state.status_code == 200
            assert 'config' in r_state.json()

            r_diag = client.get('/api/discovery/diagnostics')
            assert r_diag.status_code == 200
            assert r_diag.json()['ok'] is True

            r_scan = client.post('/api/discovery/scan', json={'mode': 'quick'})
            assert r_scan.status_code == 200
            assert r_scan.json()['ok'] is True

            r_clr = client.post('/api/discovery/cache/clear')
            assert r_clr.status_code == 200
            assert r_clr.json()['ok'] is True

            r_cancel = client.post('/api/discovery/cancel')
            assert r_cancel.status_code == 200
            assert r_cancel.json()['ok'] is True

            # Verify static frontend files are served and contain discovery UI hooks
            html = client.get('/').text
            assert 'btn-discovery-settings' in html
            assert 'discovery-modal' in html
            assert 'agent-detail-modal' in html
            assert '/static/discovery.js' in html
    finally:
        state.stop()


# ---------------------------------------------------------------------------
# Category F: Performance Benchmarks (Large Dir Scan & Discovery Latency)
# ---------------------------------------------------------------------------

def test_f1_performance_large_directory_bounded_scan(tmp_path: Path):
    # Create 400 subdirectories and 800 dummy files + 5 real target exes
    base = tmp_path / 'BigDisk'
    for i in range(80):
        sub = base / f'folder_{i:03d}' / 'sub'
        sub.mkdir(parents=True, exist_ok=True)
        for j in range(5):
            (sub / f'file_{j}.txt').write_text('x', encoding='utf-8')
    _mk_exe(base / 'Cursor' / 'Cursor.exe')
    _mk_exe(base / 'Qoder' / 'Qoder.exe')

    t0 = time.perf_counter()
    summary = scan_portable_directories(
        [ScanDirConfig(path=str(base), enabled=True, max_depth=3)],
        build_agent_catalog(),
        pe_reader=lambda _p: _pe_ok(),
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    found_ids = {m.agent_id for m in summary.matches}
    assert 'cursor' in found_ids
    assert 'qoder' in found_ids
    assert elapsed_ms < 5000.0, f'Large scan too slow: {elapsed_ms:.1f} ms'


# ---------------------------------------------------------------------------
# Category G: RC2 P0-01 Live-Host Discovery API & Config-Write Consistency
# ---------------------------------------------------------------------------

def test_g1_live_host_discovery_routes_config_persistence_and_rescan_consistency(tmp_path: Path, monkeypatch):
    import backend_server
    import agent_registry

    home = tmp_path / 'home'
    local_app = tmp_path / 'local'
    roaming = tmp_path / 'roaming'
    prog_files = tmp_path / 'pf'
    for d in (home, local_app, roaming, prog_files):
        d.mkdir(parents=True, exist_ok=True)

    scan_dir = tmp_path / 'PortableAgents'
    cursor_exe = _mk_exe(scan_dir / 'Cursor' / 'Cursor.exe')
    claude_cli = _mk_exe(tmp_path / 'bin' / 'claude.exe')

    import agent_discovery.resolver as resolver_mod
    monkeypatch.setattr(agent_registry, 'USER_HOME', home)
    monkeypatch.setattr('agent_discovery.models.config_path', lambda _h=None: home / '.agent-bench' / 'discovery-config.json')
    monkeypatch.setattr('agent_discovery.path_cache.cache_file_path', lambda _h=None: home / '.agent-bench' / 'discovery-cache.json')
    orig_discover_all = resolver_mod.discover_all

    def _isolated_discover_all(**kw):
        kw.setdefault('home', home)
        kw.setdefault('local_app', local_app)
        kw.setdefault('roaming', roaming)
        kw.setdefault('program_files', prog_files)
        kw.setdefault('registry_index', RegistryIndex(user_path=[str(claude_cli.parent)]))
        kw.setdefault('shortcuts', [])
        kw.setdefault('running_processes', [])
        kw.setdefault('process_path', str(claude_cli.parent))
        kw.setdefault('package_check', lambda f: MsixPackageInfo(package_family=f, installed=False))
        kw.setdefault('pe_reader', lambda _p: _pe_ok(product_name='Cursor', company_name='Anysphere'))
        return orig_discover_all(**kw)

    monkeypatch.setattr(resolver_mod, 'discover_all', _isolated_discover_all)
    svc = AgentDiscoveryService(home=home)
    monkeypatch.setattr(agent_registry, 'get_discovery_service', lambda: svc)
    monkeypatch.setattr(agent_registry, '_UNIFIED_RESULT', None)

    state = backend_server.BenchBackendState(
        use_live_host=True,
        initial_season='spring',
        initial_weather='clear-day',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=False,
    )
    app = backend_server.create_app(state)
    try:
        with TestClient(app) as client:
            # 1. GET /api/discovery/state (live host, auto_scan=True -> must NOT raise TypeError 500)
            r_state = client.get('/api/discovery/state')
            assert r_state.status_code == 200, r_state.text
            body = r_state.json()
            assert body['liveHost'] is True
            assert 'config' in body
            assert body['stats']['supportedCount'] >= 35
            agents_by_id = {a['agentId']: a for a in body['agents']}
            assert agents_by_id['claude']['hasCli'] is True

            # 2. GET /api/discovery/diagnostics
            r_diag = client.get('/api/discovery/diagnostics')
            assert r_diag.status_code == 200, r_diag.text
            diag = r_diag.json()
            assert diag.get('ok') is True and 'report' in diag

            # 3. POST /api/discovery/scan-dirs add + persistence + duplicate guard
            r_add = client.post('/api/discovery/scan-dirs', json={'action': 'add', 'path': str(scan_dir), 'maxDepth': 3})
            assert r_add.status_code == 200, r_add.text
            add_j = r_add.json()
            assert add_j['configSaved'] is True
            assert add_j['scanSucceeded'] is True
            assert add_j['duplicate'] is False
            add_agents = {a['agentId']: a for a in add_j['discovery']['agents']}
            assert add_agents['cursor']['hasDesktop'] is True
            persisted = load_discovery_config(home)
            assert len(persisted.scan_dirs) == 1

            r_dup = client.post('/api/discovery/scan-dirs', json={'action': 'add', 'path': str(scan_dir), 'maxDepth': 3})
            assert r_dup.status_code == 200, r_dup.text
            dup_j = r_dup.json()
            assert dup_j['duplicate'] is True
            assert len(load_discovery_config(home).scan_dirs) == 1

            # 4. POST /api/discovery/manual-path
            r_man = client.post('/api/discovery/manual-path', json={'agentId': 'cursor', 'channel': 'desktop', 'path': str(cursor_exe)})
            assert r_man.status_code == 200, r_man.text
            assert r_man.json()['configSaved'] is True

            # 5. POST /api/discovery/cache/clear MUST NOT clear manual paths or scan dirs
            r_clr = client.post('/api/discovery/cache/clear', json={})
            assert r_clr.status_code == 200, r_clr.text
            persisted_after = load_discovery_config(home)
            assert len(persisted_after.scan_dirs) == 1
            assert 'cursor' in persisted_after.manual_desktop_paths

            # 6. POST /api/discovery/scan & cancel
            r_scan = client.post('/api/discovery/scan', json={'mode': 'full'})
            assert r_scan.status_code == 200, r_scan.text
            assert r_scan.json()['scanSucceeded'] is True
            r_cancel = client.post('/api/discovery/cancel', json={})
            assert r_cancel.status_code == 200, r_cancel.text

            # 7. Config saved but rescan fails -> explicit partial-success semantics (configSaved=True, scanSucceeded=False)
            def _boom(*_a, **_kw):
                raise RuntimeError('simulated scan failure')

            monkeypatch.setattr(state, 'refresh_agent_icons', _boom)
            r_partial = client.post('/api/discovery/config', json={'sources': {'running_processes': False}})
            assert r_partial.status_code == 200, r_partial.text
            pj = r_partial.json()
            assert pj['configSaved'] is True
            assert pj['scanSucceeded'] is False
            assert pj['errorCode'] == 'RESCAN_FAILED'
            assert '设置已保存' in pj['errorMessage']
            assert load_discovery_config(home).sources['running_processes'] is False
    finally:
        if hasattr(state, 'stop'):
            state.stop()


# ---------------------------------------------------------------------------
# Category H: RC2 P0-02 DSH vs DSH Tauri Identity & Cross-Agent Conflict Matrix
# ---------------------------------------------------------------------------

def test_h1_dsh_vs_dsh_tauri_identity_and_conflict_matrix(tmp_path: Path):
    def _run_case(setup_fn, *, reverse_dirs: bool = False):
        case_dir = tmp_path / f'case_{time.time_ns()}'
        home = case_dir / 'home'
        local_app = case_dir / 'local'
        roaming = case_dir / 'roaming'
        prog_files = case_dir / 'pf'
        for d in (home, local_app, roaming, prog_files):
            d.mkdir(parents=True, exist_ok=True)
        scan_dirs, pe_map = setup_fn(case_dir)
        if reverse_dirs:
            scan_dirs = list(reversed(scan_dirs))
        cfg = DiscoveryConfig(scan_dirs=[ScanDirConfig(path=str(p), enabled=True, max_depth=3) for p in scan_dirs])
        return discover_all(
            home=home,
            local_app=local_app,
            roaming=roaming,
            program_files=prog_files,
            config=cfg,
            registry_index=RegistryIndex(),
            shortcuts=[],
            running_processes=[],
            process_path='',
            package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
            pe_reader=lambda p: pe_map.get(canonical_path_key(p), _pe_ok()),
            use_cache=False,
            save_cache=False,
        )

    # Case 1 & 2: Both installed in same portable dir (normal & reversed order)
    def _both_installed(root: Path):
        p1 = root / 'p1'
        p2 = root / 'p2'
        dsh_exe = _mk_exe(p1 / 'DSH Desktop' / 'DSH Desktop.exe')
        tauri_exe = _mk_exe(p2 / 'Deepseek Harness Desktop' / 'deepseek-harness-desktop.exe')
        pe_map = {
            canonical_path_key(dsh_exe): _pe_ok(product_name='DSH Desktop', company_name='GitHub, Inc.', file_version='2.0.5'),
            canonical_path_key(tauri_exe): _pe_ok(product_name='DSH Tauri', company_name='dsh-tauri', file_version='0.30.4'),
        }
        return [p1, p2], pe_map

    r_fwd = _run_case(_both_installed, reverse_dirs=False)
    r_rev = _run_case(_both_installed, reverse_dirs=True)
    for res in (r_fwd, r_rev):
        dsh = res.installations['dsh']
        tauri = res.installations['dsh-tauri']
        assert dsh.has_desktop is True
        assert tauri.has_desktop is True
        assert Path(dsh.desktop_exe).name == 'DSH Desktop.exe'
        assert Path(tauri.desktop_exe).name == 'deepseek-harness-desktop.exe'
        assert canonical_path_key(dsh.desktop_exe) != canonical_path_key(tauri.desktop_exe)

    # Case 3: Only DSH Desktop installed -> dsh-tauri MUST NOT be marked installed
    def _only_dsh(root: Path):
        p1 = root / 'p1'
        dsh_exe = _mk_exe(p1 / 'DSH Desktop' / 'DSH Desktop.exe')
        return [p1], {canonical_path_key(dsh_exe): _pe_ok(product_name='DSH Desktop', company_name='GitHub, Inc.', file_version='2.0.5')}

    r_only_dsh = _run_case(_only_dsh)
    assert r_only_dsh.installations['dsh'].has_desktop is True
    assert r_only_dsh.installations['dsh-tauri'].has_desktop is False

    # Case 4: Only DSH Tauri installed -> dsh-tauri owns it, dsh MUST NOT steal it
    def _only_tauri(root: Path):
        p1 = root / 'p1'
        tauri_exe = _mk_exe(p1 / 'Deepseek Harness Desktop' / 'deepseek-harness-desktop.exe')
        return [p1], {canonical_path_key(tauri_exe): _pe_ok(product_name='DSH Tauri', company_name='dsh-tauri', file_version='0.30.4')}

    r_only_tauri = _run_case(_only_tauri)
    assert r_only_tauri.installations['dsh-tauri'].has_desktop is True
    assert Path(r_only_tauri.installations['dsh-tauri'].desktop_exe).name == 'deepseek-harness-desktop.exe'
    assert r_only_tauri.installations['dsh'].has_desktop is False

    # Case 5: Filename vs ProductName mismatch ('DSH Desktop.exe' actually has ProductName='DSH Tauri')
    def _mismatch_pe(root: Path):
        p1 = root / 'p1'
        misnamed = _mk_exe(p1 / 'Misnamed' / 'DSH Desktop.exe')
        return [p1], {canonical_path_key(misnamed): _pe_ok(product_name='DSH Tauri', company_name='dsh-tauri', file_version='0.30.4')}

    r_mis = _run_case(_mismatch_pe)
    assert r_mis.installations['dsh'].has_desktop is False


# ---------------------------------------------------------------------------
# Category I: RC2 P0-03 Invalid Executable / Disguised PE Matrix
# ---------------------------------------------------------------------------

def test_i1_invalid_pe_and_disguised_executable_matrix(tmp_path: Path):
    from agent_discovery.validation import has_valid_pe_structure, verify_desktop_identity, check_cli_candidate

    # 1. Empty 0-byte .exe
    empty_exe = tmp_path / 'empty' / 'Cursor.exe'
    empty_exe.parent.mkdir(parents=True)
    empty_exe.write_bytes(b'')
    assert has_valid_pe_structure(empty_exe) is False

    # 2. Plain text disguised as Cursor.exe (exact QA reproduction)
    txt_exe = tmp_path / 'txt' / 'Cursor.exe'
    txt_exe.parent.mkdir(parents=True)
    txt_exe.write_text('not a real executable\n', encoding='utf-8')
    assert has_valid_pe_structure(txt_exe) is False
    ok_d, _, _ = verify_desktop_identity(txt_exe, expected_exes=('Cursor.exe',), product_keywords=('cursor',), publishers=('anysphere',))
    assert ok_d is False
    ok_c, _, _, _ = check_cli_candidate(txt_exe, desktop_paths=set())
    assert ok_c is False

    # 3. MZ header + garbage bytes (no PE\0\0)
    mz_garbage = tmp_path / 'mz' / 'Cursor.exe'
    mz_garbage.parent.mkdir(parents=True)
    mz_garbage.write_bytes(b'MZ' + b'x' * 256)
    assert has_valid_pe_structure(mz_garbage) is False

    # 4. Truncated Optional Header
    trunc = tmp_path / 'trunc' / 'Cursor.exe'
    trunc.parent.mkdir(parents=True)
    trunc.write_bytes(_minimal_pe_bytes(512)[:200])
    assert has_valid_pe_structure(trunc) is False

    # 5. DLL disguised as .exe (IMAGE_FILE_DLL bit 0x2000 set)
    dll_bytes = bytearray(_minimal_pe_bytes(512))
    struct.pack_into('<H', dll_bytes, 0x80 + 4 + 18, 0x2002)
    dll_exe = tmp_path / 'dll' / 'Cursor.exe'
    dll_exe.parent.mkdir(parents=True)
    dll_exe.write_bytes(bytes(dll_bytes))
    assert has_valid_pe_structure(dll_exe) is False

    # 6. Manual invalid .exe in discover_all -> marked invalid_executable, installed=False
    home = tmp_path / 'h'
    for d in (home, tmp_path / 'l', tmp_path / 'r', tmp_path / 'p'):
        d.mkdir(parents=True, exist_ok=True)
    cfg = DiscoveryConfig(manual_desktop_paths={'cursor': str(txt_exe)})
    res = discover_all(
        home=home,
        local_app=tmp_path / 'l',
        roaming=tmp_path / 'r',
        program_files=tmp_path / 'p',
        config=cfg,
        registry_index=RegistryIndex(),
        shortcuts=[],
        running_processes=[],
        process_path='',
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        use_cache=False,
        save_cache=False,
    )
    cur = res.installations['cursor']
    assert cur.installed is False
    assert cur.has_desktop is False
    assert cur.manual_invalid['desktop'] is True
    assert cur.desktop_status == ValidationStatus.INVALID_EXECUTABLE.value


# ---------------------------------------------------------------------------
# Category J: RC2 P1-01 Claude Desktop vs CLI & Running-Process Separation
# ---------------------------------------------------------------------------

def test_j1_claude_desktop_vs_cli_and_running_status_matrix(tmp_path: Path):
    home = tmp_path / 'home'
    local_app = tmp_path / 'local'
    roaming = tmp_path / 'roaming'
    prog_files = tmp_path / 'pf'
    for d in (home, local_app, roaming, prog_files):
        d.mkdir(parents=True, exist_ok=True)

    # Scenario 1: CLI-only (claude.exe in ~/.local/bin) -> MUST NOT be detected as Desktop!
    cli_bin = _mk_exe(home / '.local' / 'bin' / 'claude.exe')
    res_cli = discover_all(
        home=home,
        local_app=local_app,
        roaming=roaming,
        program_files=prog_files,
        registry_index=RegistryIndex(user_path=[str(cli_bin.parent)]),
        shortcuts=[],
        running_processes=[RunningProcessInfo(pid=201, exe_name='claude.exe', exe_path=cli_bin)],
        process_path=str(cli_bin.parent),
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(product_name='Claude Code', company_name='Anthropic'),
        use_cache=False,
        save_cache=False,
    )
    cl1 = res_cli.installations['claude']
    assert cl1.has_cli is True
    assert cl1.has_desktop is False
    assert cl1.kind == 'CLI'
    assert cl1.running_cli is True
    assert cl1.running_desktop is False

    # Scenario 2: Both Claude Desktop (with Electron resources/app.asar) and Claude CLI
    desk_dir = local_app / 'AnthropicClaude' / 'app-1.0.0'
    desk_exe = _mk_exe(desk_dir / 'claude.exe')
    (desk_dir / 'resources').mkdir(parents=True, exist_ok=True)
    (desk_dir / 'resources' / 'app.asar').write_bytes(b'asar')
    res_both = discover_all(
        home=home,
        local_app=local_app,
        roaming=roaming,
        program_files=prog_files,
        registry_index=RegistryIndex(
            user_path=[str(cli_bin.parent)],
            uninstall=[UninstallEntry(display_name='Claude', install_location=str(desk_dir), display_icon=f'"{desk_exe}",0', publisher='Anthropic')],
        ),
        shortcuts=[],
        running_processes=[RunningProcessInfo(pid=202, exe_name='claude.exe', exe_path=desk_exe)],
        process_path=str(cli_bin.parent),
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda p: _pe_ok(product_name='Claude', company_name='Anthropic'),
        use_cache=False,
        save_cache=False,
    )
    cl2 = res_both.installations['claude']
    assert cl2.has_desktop is True
    assert cl2.has_cli is True
    assert cl2.kind == 'Desktop + CLI'
    assert canonical_path_key(cl2.desktop_exe) != canonical_path_key(cl2.cli_exe)
    assert cl2.running_desktop is True
    assert cl2.running_cli is False


# ---------------------------------------------------------------------------
# Category K: RC2 P1-02 Bench Core CLI Invocation Consistency & Non-Fallback
# ---------------------------------------------------------------------------

def test_k1_bench_core_manual_cli_consistency_and_non_fallback(tmp_path: Path, monkeypatch):
    import agent_registry
    import bench_core

    home = tmp_path / 'home'
    local_app = tmp_path / 'local'
    roaming = tmp_path / 'roaming'
    prog_files = tmp_path / 'pf'
    for d in (home, local_app, roaming, prog_files):
        d.mkdir(parents=True, exist_ok=True)

    path_cli = _mk_exe(tmp_path / 'path_bin' / 'claude.exe')
    manual_valid_cli = _mk_exe(tmp_path / 'manual_bin' / 'custom_claude.exe')
    manual_invalid_cli = tmp_path / 'manual_bin' / 'broken_claude.exe'
    manual_invalid_cli.write_text('not a valid PE', encoding='utf-8')

    monkeypatch.setattr(agent_registry, 'USER_HOME', home)
    monkeypatch.setattr('agent_discovery.models.config_path', lambda _h=None: home / '.agent-bench' / 'discovery-config.json')
    monkeypatch.setattr('agent_discovery.path_cache.cache_file_path', lambda _h=None: home / '.agent-bench' / 'discovery-cache.json')

    # 1. Valid manual CLI path -> command_for MUST return exact manual path
    cfg_ok = DiscoveryConfig(manual_cli_paths={'claude': str(manual_valid_cli)})
    save_discovery_config(cfg_ok, home)
    res_ok = discover_all(
        home=home, local_app=local_app, roaming=roaming, program_files=prog_files,
        config=cfg_ok, registry_index=RegistryIndex(user_path=[str(path_cli.parent)]),
        shortcuts=[], running_processes=[], process_path=str(path_cli.parent),
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(), use_cache=False, save_cache=False,
    )
    prompt_file = tmp_path / 'prompt.txt'
    prompt_file.write_text('hello', encoding='utf-8')
    cfg_dir = tmp_path / 'claude_cfg'
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(agent_registry, '_UNIFIED_RESULT', res_ok)
    cmd_ok, _env_ok = bench_core.command_for('claude', cfg_dir, prompt_file, None, True)
    assert canonical_path_key(cmd_ok[0]) == canonical_path_key(manual_valid_cli)

    # 2. Invalid manual CLI path -> command_for MUST raise FileNotFoundError (NO silent fallback to PATH)
    cfg_bad = DiscoveryConfig(manual_cli_paths={'claude': str(manual_invalid_cli)})
    save_discovery_config(cfg_bad, home)
    res_bad = discover_all(
        home=home, local_app=local_app, roaming=roaming, program_files=prog_files,
        config=cfg_bad, registry_index=RegistryIndex(user_path=[str(path_cli.parent)]),
        shortcuts=[], running_processes=[], process_path=str(path_cli.parent),
        package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda _p: _pe_ok(), use_cache=False, save_cache=False,
    )
    monkeypatch.setattr(agent_registry, '_UNIFIED_RESULT', res_bad)
    with pytest.raises(FileNotFoundError):
        bench_core.command_for('claude', cfg_dir, prompt_file, None, True)


# ---------------------------------------------------------------------------
# Category L: RC2 P1-05 & P1-06 Cache Invalidation & User Manifest Preservation
# ---------------------------------------------------------------------------

def test_l1_cache_invalidation_on_tampered_exe_and_manifest_preservation(tmp_path: Path, monkeypatch):
    import agent_registry

    home = tmp_path / 'home'
    local_app = tmp_path / 'local'
    roaming = tmp_path / 'roaming'
    prog_files = tmp_path / 'pf'
    for d in (home, local_app, roaming, prog_files):
        d.mkdir(parents=True, exist_ok=True)

    scan_dir = tmp_path / 'Apps'
    cursor_exe = _mk_exe(scan_dir / 'Cursor' / 'Cursor.exe')
    cfg = DiscoveryConfig(scan_dirs=[ScanDirConfig(path=str(scan_dir), enabled=True, max_depth=3)])

    # First scan succeeds
    r1 = discover_all(
        home=home, local_app=local_app, roaming=roaming, program_files=prog_files,
        config=cfg, registry_index=RegistryIndex(), shortcuts=[], running_processes=[],
        process_path='', package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        pe_reader=lambda p: _pe_ok(product_name='Cursor', company_name='Anysphere') if p.read_bytes()[:2] == b'MZ' else PeMetadata(is_pe=False),
        use_cache=False, save_cache=False,
    )
    assert r1.installations['cursor'].has_desktop is True

    # Replace Cursor.exe with plain text -> rescan MUST reject it
    cursor_exe.write_text('corrupted plain text', encoding='utf-8')
    r2 = discover_all(
        home=home, local_app=local_app, roaming=roaming, program_files=prog_files,
        config=cfg, registry_index=RegistryIndex(), shortcuts=[], running_processes=[],
        process_path='', package_check=lambda f: MsixPackageInfo(package_family=f, installed=False),
        use_cache=False, save_cache=False,
    )
    assert r2.installations['cursor'].has_desktop is False
    assert r2.installations['cursor'].installed is False

    # User manifest in agents.d/*.json preserved across refresh_registry
    agents_d = home / '.agent-bench' / 'agents.d'
    agents_d.mkdir(parents=True, exist_ok=True)
    (agents_d / 'my-custom.json').write_text(json.dumps({
        'id': 'my-custom-agent',
        'name': 'My Custom Agent',
        'category': 'Custom',
    }), encoding='utf-8')
    loaded_manifests = agent_registry._load_user_manifest_specs(home)
    assert 'my-custom' in loaded_manifests
