"""Agent Bench 1.1.5 RC6 regression tests: P0/P1 failure assertions and behavioral contracts.

Covers:
  - RC6-01: Stale commit prevention on full scan, regular-partial scan, and partialEscalation
  - RC6-02: Revoked / updated manual path takes immediate effect before next invocation without rescan
  - RC6-03: In-place replacement of verified/confirmed manual path requires identity-bound re-confirmation
  - RC6-04: Persistence failure (shared state, cache, stats, config, lock timeout) is surfaced & recoverable
  - RC6-05: Static parsing of Cursor (optional promote-staged loop) and DSH (SET variable expansion) CLIs
  - RC6-06: Unified release-files.txt and installer payload inputs (no silent skips, consistent icon)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import time
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent
APP = ROOT / 'app'
for p in (str(ROOT), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)

import agent_discovery.resolver as R
from agent_discovery import AgentDiscoveryService, DiscoveryConfig, ScanDirConfig
from agent_discovery.catalog import catalog_by_id
from agent_discovery.models import (
    InvocationError,
    config_path,
    discovery_state_path,
    legacy_cli_paths_file,
    load_discovery_config,
    load_shared_state,
    save_discovery_config,
    scan_stats_path,
)
from agent_discovery.path_cache import cache_file_path, load_discovery_cache
from agent_discovery.validation import (
    PEVersionInfo,
    inspect_cli_script,
    validate_cli_candidate,
    validate_manual_path,
)


def _write_minimal_pe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = bytearray(1024)
    buf[:2] = b'MZ'
    struct.pack_into('<I', buf, 0x3C, 128)
    buf[128:132] = b'PE\x00\x00'
    struct.pack_into('<HHIIIHH', buf, 132, 0x8664, 1, 0, 0, 0, 240, 0x0002)
    struct.pack_into('<H', buf, 152, 0x020B)
    path.write_bytes(buf)
    return path


def _make_claude_npm_shim(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    js = base / 'node_modules' / '@anthropic-ai' / 'claude-code' / 'cli.js'
    js.parent.mkdir(parents=True, exist_ok=True)
    js.write_text('#!/usr/bin/env node\nconsole.log("claude");\n', encoding='utf-8')
    (js.parent / 'package.json').write_text(
        json.dumps({'name': '@anthropic-ai/claude-code', 'bin': {'claude': 'cli.js'}}),
        encoding='utf-8',
    )
    cmd = base / 'claude.cmd'
    cmd.write_text(
        '@ECHO off\r\nSET dp0=%~dp0\r\n"%dp0%\\node.exe" "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n',
        encoding='utf-8',
    )
    _write_minimal_pe(base / 'node.exe')
    return cmd


def _make_cline_npm_shim(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    bin_file = base / 'node_modules' / 'cline' / 'bin' / 'cline'
    bin_file.parent.mkdir(parents=True, exist_ok=True)
    bin_file.write_text('#!/usr/bin/env node\nconsole.log("cline");\n', encoding='utf-8')
    (base / 'node_modules' / 'cline' / 'package.json').write_text(
        json.dumps({'name': 'cline', 'bin': {'cline': 'bin/cline'}}),
        encoding='utf-8',
    )
    cmd = base / 'cline.cmd'
    cmd.write_text(
        '@ECHO off\r\nSET dp0=%~dp0\r\n"%dp0%\\node.exe" "%dp0%\\node_modules\\cline\\bin\\cline" %*\r\n',
        encoding='utf-8',
    )
    _write_minimal_pe(base / 'node.exe')
    return cmd


def _disable_all_sources_cfg(scan_dirs: list[ScanDirConfig] | None = None) -> DiscoveryConfig:
    cfg = DiscoveryConfig()
    cfg.sources = dict.fromkeys(cfg.sources, False)
    cfg.scan_dirs = list(scan_dirs or [])
    return cfg


def _bind_isolated_home(monkeypatch, home: Path):
    import agent_registry as ar
    import bench_core as bc

    svc = AgentDiscoveryService(home=home)
    monkeypatch.setattr(ar, 'USER_HOME', home)
    monkeypatch.setattr(bc, 'USER_HOME', home)
    monkeypatch.setattr(ar, '_DISCOVERY_SERVICE', svc, raising=False)
    monkeypatch.setattr(ar, '_UNIFIED_RESULT', None, raising=False)
    monkeypatch.setattr(ar, 'get_discovery_service', lambda: svc)
    return svc, ar, bc


# ===========================================================================
# RC6-01 (P0): All scan modes must reject stale commits when resultRevision advances
# ===========================================================================

@pytest.mark.parametrize('mode', ['regular-partial', 'full', 'partialEscalation'])
def test_rc6_01_stale_commit_rejected_across_all_scan_modes(tmp_path, mode):
    home = tmp_path / f'home_{mode}'
    folder = home / 'portable'
    cursor_exe = _write_minimal_pe(folder / 'Cursor' / 'Cursor.exe')
    save_discovery_config(_disable_all_sources_cfg([ScanDirConfig(path=str(folder), max_depth=3)]), home)

    svc_a = AgentDiscoveryService(home=home)
    svc_b = AgentDiscoveryService(home=home)

    first = svc_a.scan(use_cache=False)
    assert first.committed is True
    assert first.installations['cursor'].has_desktop is True

    if mode == 'partialEscalation':
        prior_b = svc_b.scan(use_cache=False)
        assert prior_b.committed is True
        assert prior_b.result_revision > first.result_revision

    orig_discover = R.discover_all
    barrier_hit = {'hit': False, 'effective': None, 'b_rev': None}

    def barrier(*args, **kwargs):
        val = orig_discover(*args, **kwargs)
        if not barrier_hit['hit']:
            barrier_hit['hit'] = True
            barrier_hit['effective'] = kwargs.get('target_agent_id')
            cursor_exe.rename(home / 'Cursor.exe.held')
            b_res = svc_b.scan(use_cache=False)
            assert b_res.committed is True
            assert b_res.installations['cursor'].has_desktop is False
            barrier_hit['b_rev'] = b_res.result_revision
        return val

    target = None if mode == 'full' else 'dsh'
    with patch.object(R, 'discover_all', side_effect=barrier):
        res_a = svc_a.scan(use_cache=False, agent_id=target)

    assert barrier_hit['hit'] is True
    if mode == 'regular-partial':
        assert barrier_hit['effective'] == 'dsh'
    else:
        assert barrier_hit['effective'] is None

    # A must NOT commit stale Cursor=True over B's newer resultRevision!
    assert res_a.committed is False, f'{mode}: stale scan must not commit'
    assert res_a.stale is True, f'{mode}: stale scan must be marked stale'
    assert res_a.error_code == 'SCAN_SUPERSEDED', f'{mode}: expected SCAN_SUPERSEDED, got {res_a.error_code}'
    assert load_shared_state(home)['resultRevision'] == barrier_hit['b_rev']
    assert 'cursor' not in load_discovery_cache(home)

    # Subsequent single-agent scan and full scan must both report Cursor=False
    after_single = svc_a.scan(use_cache=False, agent_id='dsh')
    assert after_single.committed is True
    assert after_single.installations['cursor'].has_desktop is False
    after_full = svc_a.scan(use_cache=False)
    assert after_full.committed is True
    assert after_full.installations['cursor'].has_desktop is False


def test_rc6_01_http_full_scan_superseded_reflects_current_request(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import backend_server as bs

    home = tmp_path / 'http_home'
    folder = home / 'portable'
    cursor_exe = _write_minimal_pe(folder / 'Cursor' / 'Cursor.exe')
    save_discovery_config(_disable_all_sources_cfg([ScanDirConfig(path=str(folder), max_depth=3)]), home)

    svc_a, ar, _ = _bind_isolated_home(monkeypatch, home)
    svc_b = AgentDiscoveryService(home=home)

    state = bs.BenchBackendState(use_live_host=True, installed=True, auto_weather=False, allow_geo_sync=False)
    try:
        with TestClient(bs.create_app(state)) as client:
            r1 = client.post('/api/discovery/scan', json={'mode': 'full'})
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1['ok'] is True and d1['scanSucceeded'] is True
            assert any(a['agentId'] == 'cursor' and a['installed'] for a in d1['discovery']['agents'])

            orig_discover = R.discover_all
            fired = []

            def barrier(*args, **kwargs):
                val = orig_discover(*args, **kwargs)
                if not fired:
                    fired.append(True)
                    cursor_exe.rename(home / 'Cursor.held')
                    b_res = svc_b.scan(use_cache=False)
                    assert b_res.committed and not b_res.installations['cursor'].has_desktop
                return val

            with patch.object(R, 'discover_all', side_effect=barrier):
                r2 = client.post('/api/discovery/scan', json={'mode': 'full'})
            assert fired
            d2 = r2.json()
            assert d2['ok'] is False
            assert d2['scanSucceeded'] is False
            assert d2['errorCode'] == 'SCAN_SUPERSEDED'
            assert d2['discovery']['snapshotStale'] is True
    finally:
        state.stop()


# ===========================================================================
# RC6-02 (P0): Revoked or updated manual path takes immediate effect before rescan
# ===========================================================================

def test_rc6_02_revoked_manual_path_blocked_immediately_without_rescan(tmp_path, monkeypatch):
    import probe_runner as pr

    home = tmp_path / 'revoke_home'
    claude_cmd = _make_claude_npm_shim(tmp_path / 'npm_claude')
    save_discovery_config(_disable_all_sources_cfg(), home)

    svc_a, ar, bc = _bind_isolated_home(monkeypatch, home)
    svc_b = AgentDiscoveryService(home=home)

    svc_a.set_manual_path('claude', 'cli', str(claude_cmd))
    ar.refresh_registry(scan_host=True, use_cache=False)

    inv1 = bc.resolve_agent_invocation('claude', 'cli')
    assert inv1.failure_code == ''
    assert inv1.validation_status == 'verified'
    assert pr._resolve_cli_exe('claude') == str(claude_cmd)

    # B revokes Claude manual CLI path and rescans
    svc_b.set_manual_path('claude', 'cli', '')
    b_res = svc_b.scan(use_cache=False)
    assert b_res.committed is True
    assert b_res.installations['claude'].has_cli is False

    # A has NOT rescanned yet! Next invocation / command / probe MUST immediately stop using old path.
    inv2 = bc.resolve_agent_invocation('claude', 'cli')
    assert inv2.executable == '', f'revoked manual path leaked: {inv2.executable}'
    assert inv2.manual_override is False
    assert inv2.failure_code == 'DISCOVERY_SOURCE_DISABLED'
    assert pr._resolve_cli_exe('claude') is None

    prompt = home / 'prompt.txt'
    prompt.write_text('hello', encoding='utf-8')
    with pytest.raises(InvocationError):
        bc.command_for('claude', home, prompt, 'offline', True)


def test_rc6_02_updated_manual_path_p1_to_p2_takes_effect_without_rescan(tmp_path, monkeypatch):
    import probe_runner as pr

    home = tmp_path / 'swap_home'
    p1 = _make_claude_npm_shim(tmp_path / 'claude_v1')
    p2 = _make_claude_npm_shim(tmp_path / 'claude_v2')
    save_discovery_config(_disable_all_sources_cfg(), home)

    svc_a, ar, bc = _bind_isolated_home(monkeypatch, home)
    svc_b = AgentDiscoveryService(home=home)

    svc_a.set_manual_path('claude', 'cli', str(p1))
    ar.refresh_registry(scan_host=True, use_cache=False)
    assert bc.resolve_agent_invocation('claude', 'cli').target == str(p1)

    # B changes Claude manual path from P1 to P2
    svc_b.set_manual_path('claude', 'cli', str(p2))
    svc_b.scan(use_cache=False)

    # A without rescan must resolve P2, never P1
    inv = bc.resolve_agent_invocation('claude', 'cli')
    assert inv.failure_code == ''
    assert inv.target == str(p2)
    assert pr._resolve_cli_exe('claude') == str(p2)


# ===========================================================================
# RC6-03 (P0): Re-confirmation bound to actual target identity, not path history
# ===========================================================================

def test_rc6_03_verified_wrapper_replaced_with_unknown_requires_reconfirmation(tmp_path, monkeypatch):
    import probe_runner as pr

    home = tmp_path / 'reconfirm_home'
    real_claude = _make_claude_npm_shim(tmp_path / 'real_claude')
    save_discovery_config(_disable_all_sources_cfg(), home)

    svc_a, ar, bc = _bind_isolated_home(monkeypatch, home)

    wrapper = home / 'claude.cmd'
    wrapper.write_text(f'@echo off\r\ncall "{real_claude}" %*\r\n', encoding='utf-8')

    svc_a.set_manual_path('claude', 'cli', str(wrapper))
    ar.refresh_registry(scan_host=True, use_cache=False)

    inv_before = bc.resolve_agent_invocation('claude', 'cli')
    assert inv_before.failure_code == ''
    assert inv_before.validation_status == 'verified'
    assert pr._resolve_cli_exe('claude') == str(wrapper)

    # Replace wrapper in-place with unknown target (same mtime and size if possible)
    orig_stat = wrapper.stat()
    wrapper.write_text('@echo off\r\ncall internalrunner %*\r\n', encoding='utf-8')
    os.utime(wrapper, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))

    # Without rescan, invocation & probe must STOP using it and require reconfirmation!
    inv_after = bc.resolve_agent_invocation('claude', 'cli')
    assert inv_after.executable == '', f'unconfirmed replacement leaked: {inv_after}'
    assert inv_after.failure_code in ('PENDING_CONFIRMATION', 'MANUAL_RECONFIRMATION_REQUIRED')
    assert inv_after.validation_status == 'pending_confirmation'
    assert pr._resolve_cli_exe('claude') is None

    prompt = home / 'prompt.txt'
    prompt.write_text('hello', encoding='utf-8')
    with pytest.raises(InvocationError):
        bc.command_for('claude', home, prompt, 'offline', True)


def test_rc6_03_confirmed_unknown_a_replaced_with_unknown_b_same_len_and_mtime(tmp_path, monkeypatch):
    import probe_runner as pr

    home = tmp_path / 'reconfirm_ab_home'
    save_discovery_config(_disable_all_sources_cfg(), home)

    svc_a, ar, bc = _bind_isolated_home(monkeypatch, home)

    wrapper = home / 'custom_agent.cmd'
    content_a = '@echo off\r\ncall myrunner_alpha %*\r\n'
    content_b = '@echo off\r\ncall myrunner_bravo %*\r\n'
    assert len(content_a) == len(content_b)
    wrapper.write_text(content_a, encoding='utf-8')

    # First save without confirm must fail with PENDING_CONFIRMATION and return fingerprint
    with pytest.raises(ValueError) as exc_info:
        svc_a.set_manual_path('claude', 'cli', str(wrapper), confirm=False)
    assert getattr(exc_info.value, 'error_code', '') == 'PENDING_CONFIRMATION'
    fp_a = getattr(exc_info.value, 'confirmation_fingerprint', '')
    assert fp_a

    # RC7-03 contract: bare confirm=True without fingerprint must be rejected
    with pytest.raises(ValueError) as exc_bare:
        svc_a.set_manual_path('claude', 'cli', str(wrapper), confirm=True)
    assert getattr(exc_bare.value, 'error_code', '') == 'PENDING_CONFIRMATION'

    # Save with confirm=True AND original fingerprint succeeds as valid_unverified
    svc_a.set_manual_path('claude', 'cli', str(wrapper), confirm=True, confirmation_fingerprint=fp_a)
    ar.refresh_registry(scan_host=True, use_cache=False)
    inv_a = bc.resolve_agent_invocation('claude', 'cli')
    assert inv_a.failure_code == ''
    assert inv_a.validation_status == 'valid_unverified'
    assert pr._resolve_cli_exe('claude') == str(wrapper)

    # Simulate restart (fresh AgentDiscoveryService on same home) -> still recognized!
    svc_restarted = AgentDiscoveryService(home=home)
    monkeypatch.setattr(ar, '_DISCOVERY_SERVICE', svc_restarted, raising=False)
    monkeypatch.setattr(ar, 'get_discovery_service', lambda: svc_restarted)
    ar.refresh_registry(scan_host=True, use_cache=False)
    inv_restarted = bc.resolve_agent_invocation('claude', 'cli')
    assert inv_restarted.failure_code == ''
    assert inv_restarted.validation_status == 'valid_unverified'

    # Now replace unknown A with unknown B of IDENTICAL length AND identical mtime!
    st = wrapper.stat()
    wrapper.write_text(content_b, encoding='utf-8')
    os.utime(wrapper, ns=(st.st_atime_ns, st.st_mtime_ns))

    inv_b = bc.resolve_agent_invocation('claude', 'cli')
    assert inv_b.executable == '', f'replaced unknown B should require reconfirmation: {inv_b}'
    assert inv_b.failure_code in ('PENDING_CONFIRMATION', 'MANUAL_RECONFIRMATION_REQUIRED')
    assert pr._resolve_cli_exe('claude') is None

    # Rescan must also mark it invalid/pending rather than accepting silently
    res_b = svc_restarted.scan(use_cache=False)
    assert res_b.installations['claude'].has_cli is False
    assert res_b.installations['claude'].manual_invalid['cli'] is True


def test_rc6_03_cross_product_replacement_rejected_even_with_confirm(tmp_path, monkeypatch):
    home = tmp_path / 'cross_home'
    real_claude = _make_claude_npm_shim(tmp_path / 'real_claude')
    real_cline = _make_cline_npm_shim(tmp_path / 'real_cline')
    save_discovery_config(_disable_all_sources_cfg(), home)

    svc_a, ar, bc = _bind_isolated_home(monkeypatch, home)
    svc_a.set_manual_path('claude', 'cli', str(real_claude))

    # Attempting to bind Cline to Claude even with confirm=True must fail and preserve old config
    with pytest.raises(ValueError) as exc_info:
        svc_a.set_manual_path('claude', 'cli', str(real_cline), confirm=True)
    assert getattr(exc_info.value, 'error_code', '') == 'IDENTITY_MISMATCH'
    assert svc_a.get_config().manual_cli_paths.get('claude') == str(real_claude)


# ===========================================================================
# RC6-04 (P0): Persistence failures must be surfaced and recoverable
# ===========================================================================

def test_rc6_04_readonly_shared_state_reports_failure_and_recovers(tmp_path):
    home = tmp_path / 'ro_state_home'
    folder = home / 'portable'
    cursor_exe = _write_minimal_pe(folder / 'Cursor' / 'Cursor.exe')
    save_discovery_config(_disable_all_sources_cfg([ScanDirConfig(path=str(folder), max_depth=3)]), home)

    svc = AgentDiscoveryService(home=home)
    first = svc.scan(use_cache=False)
    assert first.committed is True
    assert first.result_revision == 1
    assert load_shared_state(home)['resultRevision'] == 1

    state_file = discovery_state_path(home)
    assert state_file.is_file()
    state_file.chmod(stat.S_IREAD)
    try:
        cursor_exe.rename(home / 'Cursor.held')
        failed = svc.scan(use_cache=False)
        assert failed.committed is False, 'read-only state write must NOT report committed=True'
        assert failed.stale is True, 'read-only state write must mark stale=True'
        assert failed.error_code != '', 'must return explicit persistence error code'
        assert failed.error_code != 'SCAN_SUPERSEDED', 'write failure must NOT masquerade as SCAN_SUPERSEDED'
        assert failed.result_revision == 1, 'must NOT publish bogus incremented revision'
        assert load_shared_state(home)['resultRevision'] == 1
    finally:
        state_file.chmod(stat.S_IWRITE | stat.S_IREAD)

    # Recovery after removing read-only fault
    recovered = svc.scan(use_cache=False)
    assert recovered.committed is True
    assert recovered.stale is False
    assert recovered.error_code == ''
    assert recovered.result_revision == 2
    assert load_shared_state(home)['resultRevision'] == 2
    assert recovered.installations['cursor'].has_desktop is False


# ===========================================================================
# RC6-05 (P1): Restore Cursor & DSH real CLI static recognition (no subprocess)
# ===========================================================================

def test_rc6_05_cursor_optional_promote_staged_loop_recognized_and_missing_ps1_rejected(tmp_path, monkeypatch):
    def _forbid_exec(*args, **kwargs):
        raise AssertionError('Static CLI inspection must NEVER launch subprocesses')

    monkeypatch.setattr(subprocess, 'Popen', _forbid_exec)
    monkeypatch.setattr(subprocess, 'run', _forbid_exec)

    cdir = tmp_path / 'cursor-agent'
    vdir = cdir / 'versions'
    vdir.mkdir(parents=True)
    (vdir / 'promote-staged.cmd').write_text(
        '@echo off\r\n'
        'for %%F in ("%~dp0pending-launchers\\*.pending") do if exist "%%~fF" (\r\n'
        '  copy /y "%%~fF" "%~dp0..\\cursor-agent.cmd" >nul\r\n'
        ')\r\n',
        encoding='utf-8',
    )
    ps1 = cdir / 'cursor-agent.ps1'
    ps1.write_text('param([Parameter(ValueFromRemainingArguments=$true)]$Args)\nWrite-Host "cursor"\n', encoding='utf-8')
    cmd = cdir / 'cursor-agent.cmd'
    cmd.write_text(
        '@echo off\r\n'
        'setlocal\r\n'
        'if exist "%~dp0versions\\promote-staged.cmd" call "%~dp0versions\\promote-staged.cmd"\r\n'
        'set "SCRIPT_DIR=%~dp0"\r\n'
        '%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%\\cursor-agent.ps1" %*\r\n',
        encoding='utf-8',
    )

    cursor_defn = catalog_by_id()['cursor']
    which_ok = lambda name: 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe' if 'powershell' in name.lower() else None
    insp = inspect_cli_script(cmd, which_fn=which_ok)
    assert insp.is_valid_script is True, f'Cursor cmd should be valid: {insp}'
    assert Path(insp.resolved_target).name.lower() == 'cursor-agent.ps1'

    out = validate_cli_candidate(cmd, cursor_defn, which_fn=which_ok)
    assert out.ok is True, f'Cursor validation failed: {out}'
    assert out.validation_status == 'verified'

    # If actual main entry cursor-agent.ps1 is missing, MUST reject!
    ps1.unlink()
    insp_missing = inspect_cli_script(cmd, which_fn=which_ok)
    assert insp_missing.is_valid_script is False
    out_missing = validate_cli_candidate(cmd, cursor_defn, which_fn=which_ok)
    assert out_missing.ok is False
    assert out_missing.error_code == 'CLI_SHIM_TARGET_MISSING'


def test_rc6_05_dsh_set_variable_expansion_and_missing_require_rejected(tmp_path, monkeypatch):
    def _forbid_exec(*args, **kwargs):
        raise AssertionError('Static CLI inspection must NEVER launch subprocesses')

    monkeypatch.setattr(subprocess, 'Popen', _forbid_exec)
    monkeypatch.setattr(subprocess, 'run', _forbid_exec)

    # Use Chinese + space directory to test path robustness
    root = tmp_path / '中文 目录' / 'AgentCLI'
    bin_dir = root / 'cli' / 'bin'
    dsh_bin = root / 'cli' / 'dsh' / 'bin'
    rt_dir = root / 'desktop-agents' / 'Deepseek Harness Desktop' / 'runtime' / 'win32-x64'
    bin_dir.mkdir(parents=True)
    dsh_bin.mkdir(parents=True)
    rt_dir.mkdir(parents=True)

    asar_cjs = dsh_bin / 'asar-native.cjs'
    console_cjs = dsh_bin / 'console-hide.cjs'
    asar_cjs.write_text('module.exports = {};\n', encoding='utf-8')
    console_cjs.write_text('module.exports = {};\n', encoding='utf-8')
    def _build_valid_dsh_asar() -> bytes:
        import json as _json
        import struct as _struct
        payload = b'console.log("dsh");\n'
        header_obj = {
            'files': {
                'node_modules': {
                    'files': {
                        '@deepseek-ai': {
                            'files': {
                                'dsh': {
                                    'files': {
                                        'lib': {
                                            'files': {
                                                'bin.js': {'size': len(payload), 'offset': '0'}
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        hdr = _json.dumps(header_obj, separators=(',', ':')).encode('utf-8')
        pad = (4 - (len(hdr) % 4)) % 4
        hdr_padded = hdr + (b'\x00' * pad)
        pickle = _struct.pack('<IIII', 4, len(hdr_padded) + 8, len(hdr_padded) + 4, len(hdr))
        return pickle + hdr_padded + payload

    valid_asar_bytes = _build_valid_dsh_asar()
    core_asar = root / 'cli' / 'dsh' / 'dependencies' / 'dsh' / 'core.asar'
    core_asar.parent.mkdir(parents=True, exist_ok=True)
    core_asar.write_bytes(valid_asar_bytes)
    rt_exe = _write_minimal_pe(rt_dir / 'DSH Tauri.exe')

    import base64 as _b64
    dsh_eval_b64 = _b64.b64encode(
        b"import { pathToFileURL } from 'node:url'; await import(pathToFileURL(process.env.DSH_BIN).href);"
    ).decode('ascii')
    dsh_cmd = bin_dir / 'dsh.cmd'
    dsh_cmd.write_text(
        '@echo off\r\n'
        'setlocal\r\n'
        f'set "ROOT={root}"\r\n'
        'set "DSH_ASAR=%ROOT%\\cli\\dsh\\dependencies\\dsh\\core.asar"\r\n'
        'set "NODE_BIN=%ROOT%\\desktop-agents\\Deepseek Harness Desktop\\runtime\\win32-x64\\DSH Tauri.exe"\r\n'
        'set "DSH_BIN=%DSH_ASAR%\\node_modules\\@deepseek-ai\\dsh\\lib\\bin.js"\r\n'
        f'"%NODE_BIN%" --require "%ROOT%\\cli\\dsh\\bin\\asar-native.cjs" --require "%ROOT%\\cli\\dsh\\bin\\console-hide.cjs" --use-system-ca --input-type=module "--eval=import(\'data:text/javascript;base64,{dsh_eval_b64}\')" %*\r\n',
        encoding='utf-8',
    )

    dsh_defn = catalog_by_id()['dsh']
    insp = inspect_cli_script(dsh_cmd)
    assert insp.is_valid_script is True, f'DSH cmd should be valid: {insp}'

    out = validate_cli_candidate(dsh_cmd, dsh_defn)
    assert out.ok is True, f'DSH validation failed: {out}'
    assert out.validation_status == 'verified'

    # Missing core.asar main archive must not be verified (RC7-05)
    core_asar.unlink()
    insp_no_asar = inspect_cli_script(dsh_cmd)
    assert insp_no_asar.is_valid_script is False
    out_no_asar = validate_cli_candidate(dsh_cmd, dsh_defn)
    assert out_no_asar.validation_status != 'verified'
    core_asar.write_bytes(valid_asar_bytes)

    # Missing required --require CJS must be rejected
    asar_cjs.unlink()
    insp_missing_cjs = inspect_cli_script(dsh_cmd)
    assert insp_missing_cjs.is_valid_script is False
    out_missing_cjs = validate_cli_candidate(dsh_cmd, dsh_defn)
    assert out_missing_cjs.ok is False
    assert out_missing_cjs.error_code == 'CLI_SHIM_TARGET_MISSING'

    # Restore CJS, remove runtime EXE -> must be rejected
    asar_cjs.write_text('module.exports = {};\n', encoding='utf-8')
    rt_exe.unlink()
    insp_missing_rt = inspect_cli_script(dsh_cmd)
    assert insp_missing_rt.is_valid_script is False
    out_missing_rt = validate_cli_candidate(dsh_cmd, dsh_defn)
    assert out_missing_rt.ok is False


# ===========================================================================
# RC6-06 (P1): Unified release-files.txt and installer inputs
# ===========================================================================

def test_rc6_02_corrupt_config_refuses_and_stale_legacy_cli_paths_never_resurrects(tmp_path, monkeypatch):
    home = tmp_path / 'corrupt_legacy_home'
    claude_cmd = _make_claude_npm_shim(tmp_path / 'npm_claude_leg')
    save_discovery_config(_disable_all_sources_cfg(), home)

    # Stale legacy cli_paths.json after discovery_config.json already exists must NOT resurrect manual path
    legacy_cli_paths_file(home).write_text(json.dumps({'claude': str(claude_cmd)}), encoding='utf-8')
    loaded = load_discovery_config(home)
    assert 'claude' not in loaded.manual_cli_paths

    svc_a, ar, bc = _bind_isolated_home(monkeypatch, home)
    ar.refresh_registry(scan_host=True, use_cache=False)
    assert ar.load_manual_cli_paths(home) == {}

    # Corrupt discovery_config.json must refuse invocation with CONFIG_READ_ERROR
    config_path(home).write_text('{corrupt-json', encoding='utf-8')
    inv = bc.resolve_agent_invocation('claude', 'cli')
    assert inv.executable == ''
    assert inv.failure_code == 'CONFIG_READ_ERROR'


def test_rc6_03_inner_delegation_change_and_inflight_confirm_mismatch_and_normal_upgrade(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import backend_server as bs

    home = tmp_path / 'rc6_03_http_home'
    save_discovery_config(_disable_all_sources_cfg(), home)
    svc_a, ar, bc = _bind_isolated_home(monkeypatch, home)

    # 1) Outer wrapper unchanged, inner script changed from unknown A -> unknown B
    inner = home / 'inner_tool.cmd'
    inner.write_text('@echo off\r\ncall alpha_runner %*\r\n', encoding='utf-8')
    outer = home / 'outer_wrap.cmd'
    outer.write_text(f'@echo off\r\ncall "{inner}" %*\r\n', encoding='utf-8')

    state = bs.BenchBackendState(use_live_host=True, installed=True, auto_weather=False, allow_geo_sync=False)
    try:
        with TestClient(bs.create_app(state)) as client:
            r1 = client.post('/api/discovery/manual-path', json={'agentId': 'claude', 'channel': 'cli', 'path': str(outer), 'confirm': False})
            assert r1.status_code == 422
            p1 = r1.json()
            assert p1['errorCode'] == 'PENDING_CONFIRMATION'
            fp1 = p1.get('confirmationFingerprint', '')
            assert fp1.startswith('sha256:')

            # Target changes BEFORE user clicks confirm -> passing old fp1 must be rejected!
            inner.write_text('@echo off\r\ncall bravo_runner %*\r\n', encoding='utf-8')
            r2 = client.post('/api/discovery/manual-path', json={'agentId': 'claude', 'channel': 'cli', 'path': str(outer), 'confirm': True, 'confirmationFingerprint': fp1})
            assert r2.status_code == 422
            p2 = r2.json()
            assert p2['errorCode'] == 'PENDING_CONFIRMATION'
            fp2 = p2.get('confirmationFingerprint', '')
            assert fp2 and fp2 != fp1

            # Confirming with current fp2 succeeds via legacy /api/agents/cli-path with X-Bench-Fingerprint: 1
            r3_no_hdr = client.post('/api/agents/cli-path', json={'agent': 'claude', 'path': str(outer), 'confirm': True, 'confirmationFingerprint': fp2})
            assert r3_no_hdr.status_code == 403
            r3 = client.post('/api/agents/cli-path', headers={'X-Bench-Fingerprint': '1'}, json={'agent': 'claude', 'path': str(outer), 'confirm': True, 'confirmationFingerprint': fp2})
            assert r3.status_code == 200 and r3.json()['ok'] is True
            assert bc.resolve_agent_invocation('claude', 'cli').validation_status == 'valid_unverified'

            # Now mutate inner script again while outer wrapper is untouched -> immediately requires reconfirmation!
            inner.write_text('@echo off\r\ncall charlie_runner %*\r\n', encoding='utf-8')
            inv_mut = bc.resolve_agent_invocation('claude', 'cli')
            assert inv_mut.executable == ''
            assert inv_mut.failure_code == 'PENDING_CONFIRMATION'
    finally:
        state.stop()

    # 2) Normal upgrade of verified Claude shim continues to pass as verified without blocking
    c1 = _make_claude_npm_shim(tmp_path / 'claude_upg')
    svc_a.set_manual_path('claude', 'cli', str(c1))
    assert bc.resolve_agent_invocation('claude', 'cli').validation_status == 'verified'
    (tmp_path / 'claude_upg' / 'node_modules' / '@anthropic-ai' / 'claude-code' / 'cli.js').write_text(
        '#!/usr/bin/env node\nconsole.log("claude v2");\n', encoding='utf-8'
    )
    assert bc.resolve_agent_invocation('claude', 'cli').validation_status == 'verified'


def test_rc6_04_cache_stats_and_lock_timeout_failures_surfaced_cleanly(tmp_path, monkeypatch):
    home = tmp_path / 'fault_inject_home'
    folder = home / 'portable'
    _write_minimal_pe(folder / 'Cursor' / 'Cursor.exe')
    save_discovery_config(_disable_all_sources_cfg([ScanDirConfig(path=str(folder), max_depth=3)]), home)

    svc = AgentDiscoveryService(home=home)
    first = svc.scan(use_cache=False)
    assert first.committed is True and first.result_revision == 1

    # 1) Cache write failure -> CACHE_PERSIST_FAILED, revision unchanged
    with patch.object(R, 'save_discovery_cache', side_effect=OSError('disk full')):
        r_cache = svc.scan(use_cache=False)
    assert r_cache.committed is False and r_cache.stale is True
    assert r_cache.error_code == 'CACHE_PERSIST_FAILED'
    assert load_shared_state(home)['resultRevision'] == 1

    # 2) Stats write failure -> STATS_PERSIST_FAILED, revision unchanged
    with patch.object(R, 'save_scan_dir_stats', side_effect=OSError('stats ro')):
        r_stats = svc.scan(use_cache=False)
    assert r_stats.committed is False and r_stats.stale is True
    assert r_stats.error_code == 'STATS_PERSIST_FAILED'
    assert load_shared_state(home)['resultRevision'] == 1

    # 3) Lock timeout -> LOCK_TIMEOUT, revision unchanged
    from contextlib import contextmanager
    @contextmanager
    def _timeout_lock(*a, **kw):
        raise TimeoutError('lock busy')
        yield
    with patch.object(R, 'config_file_lock', _timeout_lock):
        r_lock = svc.scan(use_cache=False)
    assert r_lock.committed is False and r_lock.stale is True
    assert r_lock.error_code == 'LOCK_TIMEOUT'
    assert load_shared_state(home)['resultRevision'] == 1

    # 4) Clean recovery
    r_ok = svc.scan(use_cache=False)
    assert r_ok.committed is True and r_ok.stale is False and r_ok.result_revision == 2


def test_rc6_06_installer_extras_and_icon_in_release_manifest(tmp_path, monkeypatch):
    import build_release
    from tools import build_installer

    source_entries = set(build_release.files('source', include_host=False))
    # installer/AgentBench.ico must be in release-files.txt so clean rebuild uses identical icon!
    assert 'installer/AgentBench.ico' in source_entries
    # Every declared INSTALLER_EXTRAS must exist in release-files.txt (no silent omission in clean rebuild)
    for extra in build_installer.INSTALLER_EXTRAS:
        assert extra in source_entries, f'INSTALLER_EXTRAS entry missing from release-files.txt: {extra}'

    # Negative gate: missing required INSTALLER_EXTRAS must raise FileNotFoundError, never silently skip
    monkeypatch.setattr(build_installer, 'INSTALLER_EXTRAS', (*build_installer.INSTALLER_EXTRAS, 'NONEXISTENT_REQUIRED_FILE.txt'))
    with pytest.raises(FileNotFoundError, match='NONEXISTENT_REQUIRED_FILE.txt'):
        build_installer.collect_payload_files(include_host=False, require_extras=True)
