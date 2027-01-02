"""RC5 formal regression & reproduction test suite covering P0-01, P0-02, P0-03, P0-04.

Run via:
    python -B -X utf8 -m pytest tests_discovery_rc5.py -v
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import textwrap
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / 'app'
for p in (str(ROOT), str(APP_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import agent_registry as AR
import bench_core as BC
import probe_runner as PR
from agent_discovery.models import (
    DiscoveryConfig,
    ScanDirConfig,
    load_discovery_config,
    load_scan_dir_stats,
    load_shared_state,
    save_discovery_config,
)
from agent_discovery.path_cache import load_discovery_cache
import agent_discovery.resolver as R
from agent_discovery.resolver import AgentDiscoveryService
from agent_discovery.validation import inspect_cli_script, validate_manual_path
import backend_server


def _write_minimal_pe(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = bytearray(0x400)
    buf[0:2] = b'MZ'
    e_lfanew = 0x80
    struct.pack_into('<I', buf, 0x3C, e_lfanew)
    buf[e_lfanew:e_lfanew + 4] = b'PE\x00\x00'
    struct.pack_into('<HHIIIHH', buf, e_lfanew + 4, 0x8664, 1, 0, 0, 0, 0xF0, 0x0002)
    struct.pack_into('<H', buf, e_lfanew + 24, 0x020B)
    path.write_bytes(bytes(buf))


def _make_real_claude_npm_shim(base: Path, *, use_dp0_var: bool = True, create_target: bool = True) -> tuple[Path, Path]:
    shim = base / 'claude.cmd'
    target = base / 'node_modules' / '@anthropic-ai' / 'claude-code' / 'bin' / 'claude.exe'
    if create_target:
        _write_minimal_pe(target)
    if use_dp0_var:
        shim.write_text(
            '@ECHO off\r\n'
            'GOTO start\r\n'
            ':find_dp0\r\n'
            'SET dp0=%~dp0\r\n'
            'EXIT /b\r\n'
            ':start\r\n'
            'SETLOCAL\r\n'
            'CALL :find_dp0\r\n'
            '"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe"   %*\r\n',
            encoding='utf-8',
        )
    else:
        shim.write_text(
            '@ECHO off\r\n'
            '"%~dp0\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe" %*\r\n',
            encoding='utf-8',
        )
    return shim, target


def _make_extensionless_cline_npm_shim(
    base: Path,
    *,
    create_target: bool = True,
    target_content: str = '#!/usr/bin/env node\nconsole.log("cline");\n',
) -> tuple[Path, Path]:
    """Create a realistic npm shim whose target has NO file extension (matching real VM cline.cmd)."""
    shim = base / 'cline.cmd'
    target = base / 'node_modules' / 'cline' / 'bin' / 'cline'
    if create_target:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(target_content, encoding='utf-8')
        pkg = base / 'node_modules' / 'cline' / 'package.json'
        pkg.write_text(json.dumps({'name': 'cline', 'bin': {'cline': 'bin/cline'}}), encoding='utf-8')
    shim.write_text(
        '@ECHO off\r\n'
        'GOTO start\r\n'
        ':find_dp0\r\n'
        'SET dp0=%~dp0\r\n'
        'EXIT /b\r\n'
        ':start\r\n'
        'SETLOCAL\r\n'
        'CALL :find_dp0\r\n'
        'IF EXIST "%dp0%\\node.exe" (\r\n'
        '  SET "_prog=%dp0%\\node.exe"\r\n'
        ') ELSE (\r\n'
        '  SET "_prog=node"\r\n'
        '  SET PATHEXT=%PATHEXT:;.JS;=;%\r\n'
        ')\r\n'
        'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\cline\\bin\\cline" %*\r\n',
        encoding='utf-8',
    )
    return shim, target


@pytest.fixture
def isolated_registry(tmp_path: Path, monkeypatch):
    """Fully isolated registry/service fixture that restores _DISCOVERED and _UNIFIED_RESULT."""
    home = tmp_path / 'home'
    home.mkdir(parents=True, exist_ok=True)
    orig_discovered = dict(AR._DISCOVERED)
    orig_unified = AR._UNIFIED_RESULT
    svc = AgentDiscoveryService(home=home)
    monkeypatch.setattr(AR, 'USER_HOME', home)
    monkeypatch.setattr(AR, 'get_discovery_service', lambda: svc)
    monkeypatch.setattr(AR, '_UNIFIED_RESULT', None)
    try:
        yield svc, home
    finally:
        AR._DISCOVERED.clear()
        AR._DISCOVERED.update(orig_discovered)
        AR._UNIFIED_RESULT = orig_unified


def _make_isolated_client(svc: AgentDiscoveryService, home: Path):
    cfg = svc.get_config()
    cfg.sources = {k: False for k in cfg.sources}
    save_discovery_config(cfg, home)
    state = backend_server.BenchBackendState(
        use_live_host=True, auto_weather=False, allow_geo_sync=False,
    )
    state.stop()
    app = backend_server.create_app(state)
    return TestClient(app), state


# ===================================================================== P0-01
class TestP001HeaderOnlyAndExtensionlessNpm:
    def test_header_only_batch_rejected_everywhere(self, tmp_path: Path, isolated_registry, monkeypatch):
        svc, home = isolated_registry
        shim_dir = tmp_path / '中文 目录'
        shim_dir.mkdir(parents=True)
        shim, _ = _make_real_claude_npm_shim(shim_dir, use_dp0_var=True, create_target=True)

        # Fallback valid claude on PATH must NOT be used when manual path is truncated
        fallback_dir = tmp_path / 'path_fallback'
        fallback_dir.mkdir()
        _make_real_claude_npm_shim(fallback_dir, use_dp0_var=True, create_target=True)
        monkeypatch.setenv('PATH', str(fallback_dir) + os.pathsep + os.environ.get('PATH', ''))

        svc.set_manual_path('claude', 'cli', str(shim))
        assert BC.resolve_agent_invocation('claude').validation_status == 'verified'

        # Truncate in-place to header-only batch variants
        for variant in (
            '@echo off\r\n',
            '@ECHO off\r\nSETLOCAL\r\nSET dp0=%~dp0\r\nENDLOCAL\r\n',
            'REM only comment\r\n:label\r\n:: another comment\r\n',
        ):
            shim.write_text(variant, encoding='utf-8')
            insp = inspect_cli_script(shim)
            assert insp.is_valid_script is False, f'Header-only batch accepted: {variant!r}'
            out = validate_manual_path('claude', 'cli', shim)
            assert out.ok is False
            assert out.error_code == 'INVALID_EXECUTABLE'
            inv = BC.resolve_agent_invocation('claude')
            assert inv.executable == ''
            assert inv.failure_code == 'MANUAL_PATH_INVALID'
            assert PR._resolve_cli_exe('claude') is None

    def test_extensionless_cline_npm_missing_target_and_missing_node(self, tmp_path: Path, isolated_registry):
        svc, home = isolated_registry
        # 1) Missing node_modules target -> CLI_SHIM_TARGET_MISSING
        broken_dir = tmp_path / 'cline_broken'
        broken_dir.mkdir()
        broken_shim, _ = _make_extensionless_cline_npm_shim(broken_dir, create_target=False)
        insp_missing = inspect_cli_script(broken_shim, which_fn=lambda _c: 'C:\\node\\node.exe')
        assert insp_missing.is_valid_script is False
        assert insp_missing.target_exists is False
        out_missing = validate_manual_path('cline', 'cli', broken_shim, which_fn=lambda _c: 'C:\\node\\node.exe')
        assert out_missing.ok is False
        assert out_missing.error_code == 'CLI_SHIM_TARGET_MISSING'

        # 2) Target exists (extensionless), but Node runtime missing -> missing_runtime (NOT verified)
        ok_dir = tmp_path / 'cline_ok'
        ok_dir.mkdir()
        ok_shim, ok_target = _make_extensionless_cline_npm_shim(ok_dir, create_target=True)
        insp_nonode = inspect_cli_script(ok_shim, which_fn=lambda _c: None)
        assert insp_nonode.is_valid_script is True
        assert insp_nonode.target_exists is True
        assert Path(insp_nonode.resolved_target).resolve() == ok_target.resolve()
        assert insp_nonode.runtime_required == 'Node.js'
        assert insp_nonode.runtime_available is False

        out_nonode = validate_manual_path('cline', 'cli', ok_shim, which_fn=lambda _c: None)
        assert out_nonode.validation_status == 'missing_runtime'
        assert out_nonode.verified is False
        assert out_nonode.runtime_available is False

        # 3) Target exists and Node available -> verified
        out_ok = validate_manual_path('cline', 'cli', ok_shim, which_fn=lambda _c: 'C:\\node\\node.exe')
        assert out_ok.ok is True
        assert out_ok.validation_status == 'verified'
        assert out_ok.runtime_available is True

        # 4) Empty extensionless target -> rejected
        ok_target.write_text('', encoding='utf-8')
        out_empty = validate_manual_path('cline', 'cli', ok_shim, which_fn=lambda _c: 'C:\\node\\node.exe')
        assert out_empty.ok is False


# ===================================================================== P0-02
class TestP002WrapperDelegationIdentity:
    def test_outer_claude_wrapper_delegating_to_cline_rejected(self, tmp_path: Path, isolated_registry):
        svc, home = isolated_registry
        client, _ = _make_isolated_client(svc, home)

        real_dir = tmp_path / 'real_npm'
        real_dir.mkdir()
        claude_shim, _ = _make_real_claude_npm_shim(real_dir, use_dp0_var=True, create_target=True)
        cline_shim, _ = _make_extensionless_cline_npm_shim(real_dir, create_target=True)

        # Save real Claude first
        r0 = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(claude_shim), 'confirm': False,
        })
        assert r0.status_code == 200
        assert r0.json()['configSaved'] is True

        # Create outer claude.cmd delegating to real cline.cmd
        wrap_dir = tmp_path / 'wrapper_dir'
        wrap_dir.mkdir()
        spoof_claude = wrap_dir / 'claude.cmd'
        spoof_claude.write_text(f'@echo off\r\ncall "{cline_shim}" %*\r\n', encoding='utf-8')

        for confirm_val in (False, True):
            r = client.post('/api/discovery/manual-path', json={
                'agentId': 'claude', 'channel': 'cli', 'path': str(spoof_claude), 'confirm': confirm_val,
            })
            assert r.status_code == 422, f'Expected 422 for confirm={confirm_val}, got {r.status_code}: {r.text}'
            body = r.json()
            assert body['errorCode'] == 'IDENTITY_MISMATCH'
            assert body['configSaved'] is False
            assert body['requiresConfirmation'] is False

        # Legacy endpoint also rejects
        r_leg = client.post(
            '/api/agents/cli-path',
            headers={'X-Bench-Fingerprint': '1'},
            json={'agent': 'claude', 'path': str(spoof_claude)},
        )
        assert r_leg.status_code == 422
        assert r_leg.json()['errorCode'] == 'IDENTITY_MISMATCH'

        # Original valid Claude config must remain untouched
        cfg = load_discovery_config(home)
        assert Path(cfg.manual_cli_paths['claude']).resolve() == claude_shim.resolve()

    def test_cyclic_wrapper_rejected_even_with_confirm(self, tmp_path: Path, isolated_registry):
        svc, home = isolated_registry
        wdir = tmp_path / 'cycle'
        wdir.mkdir()
        a = wdir / 'claude.cmd'
        b = wdir / 'helper.cmd'
        a.write_text(f'@echo off\r\ncall "{b}" %*\r\n', encoding='utf-8')
        b.write_text(f'@echo off\r\ncall "{a}" %*\r\n', encoding='utf-8')

        out = validate_manual_path('claude', 'cli', a, allow_confirmed=True)
        assert out.ok is False
        assert out.error_code == 'INVALID_EXECUTABLE'

    def test_saved_claude_replaced_inplace_with_wrapper_to_cline_blocked(self, tmp_path: Path, isolated_registry, monkeypatch):
        svc, home = isolated_registry
        npm_dir = tmp_path / 'npm'
        npm_dir.mkdir()
        claude_shim, _ = _make_real_claude_npm_shim(npm_dir, use_dp0_var=True, create_target=True)
        cline_shim, _ = _make_extensionless_cline_npm_shim(npm_dir, create_target=True)

        svc.set_manual_path('claude', 'cli', str(claude_shim))
        assert BC.resolve_agent_invocation('claude').validation_status == 'verified'

        # In-place rewrite claude.cmd to delegate to cline.cmd
        claude_shim.write_text(f'@echo off\r\ncall "{cline_shim}" %*\r\n', encoding='utf-8')
        inv = BC.resolve_agent_invocation('claude')
        assert inv.executable == ''
        assert inv.failure_code == 'MANUAL_IDENTITY_MISMATCH'
        assert PR._resolve_cli_exe('claude') is None


# ===================================================================== P0-03
class TestP003CrossProcessConsistencyWindows:
    def test_config_read_window_does_not_stamp_new_rev_on_old_config(self, tmp_path: Path):
        home = tmp_path / 'home'
        home.mkdir()
        pdir = tmp_path / 'portable'
        _write_minimal_pe(pdir / 'Cursor' / 'Cursor.exe')

        cfg = DiscoveryConfig()
        cfg.sources = dict.fromkeys(cfg.sources, False)
        cfg.scan_dirs = [ScanDirConfig(path=str(pdir), max_depth=3)]
        save_discovery_config(cfg, home)

        svc_a = AgentDiscoveryService(home=home)
        first = svc_a.scan(use_cache=False)
        assert first.installations['cursor'].has_desktop is True

        # Simulate B removing scan dir right after A reads config (if A did not hold lock across config+state read)
        worker = textwrap.dedent("""
            import sys
            from pathlib import Path
            sys.path.insert(0, sys.argv[1])
            from agent_discovery.resolver import AgentDiscoveryService
            svc = AgentDiscoveryService(home=Path(sys.argv[2]))
            svc.remove_scan_dir(sys.argv[3])
        """)
        ran = []
        orig_get_cfg = svc_a.get_config

        def hook():
            val = orig_get_cfg()
            if not ran:
                ran.append(1)
                # Run B in a separate process with short timeout; if A holds config_file_lock,
                # B will wait until A releases it, so use non-blocking trigger via Popen
                proc = subprocess.Popen([sys.executable, '-B', '-X', 'utf8', '-c', worker, str(APP_DIR), str(home), str(pdir)])
                ran.append(proc)
            return val

        with patch.object(svc_a, 'get_config', side_effect=hook):
            res = svc_a.scan(use_cache=False)

        if len(ran) > 1:
            ran[1].wait(timeout=20)

        # Wait/verify invariants:
        # Either A saw old config and was rejected (committed=False, stale=True),
        # OR A committed BEFORE B removed the dir (in which case B's rev > res.config_revision).
        disk_state = load_shared_state(home)
        if res.committed:
            assert res.config_revision < disk_state['configRevision'] or not res.installations['cursor'].has_desktop
        else:
            assert res.stale is True

        # Single-agent refresh MUST see 0 desktop agents after B removed the dir
        single = svc_a.scan(use_cache=False, agent_id='dsh')
        assert single.installations['cursor'].has_desktop is False


# ===================================================================== P0-04
class TestP004PartialRefreshSameConfigRevision:
    def test_same_config_rev_physical_removal_by_b_invalidates_a_partial_refresh(self, tmp_path: Path):
        home = tmp_path / 'home'
        home.mkdir()
        pdir = tmp_path / 'portable'
        cursor_exe = pdir / 'Cursor' / 'Cursor.exe'
        _write_minimal_pe(cursor_exe)

        cfg = DiscoveryConfig()
        cfg.sources = dict.fromkeys(cfg.sources, False)
        cfg.scan_dirs = [ScanDirConfig(path=str(pdir), max_depth=3)]
        save_discovery_config(cfg, home)

        svc_a = AgentDiscoveryService(home=home)
        r_a1 = svc_a.scan(use_cache=False)
        assert r_a1.installations['cursor'].has_desktop is True

        # Remove physical exe WITHOUT changing config (same configRevision & cacheEpoch)
        cursor_exe.unlink()

        # Process B performs a full scan -> 0 installed, bumps shared resultRevision
        worker = textwrap.dedent("""
            import sys
            from pathlib import Path
            sys.path.insert(0, sys.argv[1])
            from agent_discovery.resolver import AgentDiscoveryService
            svc = AgentDiscoveryService(home=Path(sys.argv[2]))
            r = svc.scan(use_cache=False)
            assert r.installations['cursor'].has_desktop is False
        """)
        subprocess.check_call([sys.executable, '-B', '-X', 'utf8', '-c', worker, str(APP_DIR), str(home)], timeout=30)

        # Now A triggers single-agent refresh for 'dsh' -> MUST NOT resurrect Cursor!
        r_a2 = svc_a.scan(use_cache=False, agent_id='dsh')
        assert r_a2.committed is True
        assert r_a2.installations['cursor'].has_desktop is False

        # Reverse: restore Cursor.exe -> B full scan sees 1 -> A partial refresh must see 1
        _write_minimal_pe(cursor_exe)
        worker_restore = textwrap.dedent("""
            import sys
            from pathlib import Path
            sys.path.insert(0, sys.argv[1])
            from agent_discovery.resolver import AgentDiscoveryService
            svc = AgentDiscoveryService(home=Path(sys.argv[2]))
            r = svc.scan(use_cache=False)
            assert r.installations['cursor'].has_desktop is True
        """)
        subprocess.check_call([sys.executable, '-B', '-X', 'utf8', '-c', worker_restore, str(APP_DIR), str(home)], timeout=30)
        r_a3 = svc_a.scan(use_cache=False, agent_id='dsh')
        assert r_a3.committed is True
        assert r_a3.installations['cursor'].has_desktop is True


class TestP002MultiLayerAndUnknownTarget:
    def test_multi_layer_wrapper_to_cline_rejected_and_unknown_wrapper_requires_confirm(self, tmp_path: Path, isolated_registry):
        svc, home = isolated_registry
        client, _ = _make_isolated_client(svc, home)

        npm_dir = tmp_path / 'npm'
        npm_dir.mkdir()
        cline_shim, _ = _make_extensionless_cline_npm_shim(npm_dir, create_target=True)

        # 2-layer wrapper: claude.cmd -> step2.cmd -> cline.cmd
        wdir = tmp_path / 'wrap2'
        wdir.mkdir()
        step2 = wdir / 'step2.cmd'
        step2.write_text(f'@echo off\r\ncall "{cline_shim}" %*\r\n', encoding='utf-8')
        outer = wdir / 'claude.cmd'
        outer.write_text(f'@echo off\r\ncall "{step2}" %*\r\n', encoding='utf-8')

        r_multi = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(outer), 'confirm': True,
        })
        assert r_multi.status_code == 422
        assert r_multi.json()['errorCode'] == 'IDENTITY_MISMATCH'
        assert r_multi.json()['configSaved'] is False

        # Valid wrapper to unknown generic tool -> requires confirm, then valid_unverified (NOT verified)
        unknown_tool = wdir / 'my_custom_launcher.exe'
        _write_minimal_pe(unknown_tool)
        unknown_wrap = wdir / 'claude.cmd'
        unknown_wrap.write_text(f'@echo off\r\n"{unknown_tool}" %*\r\n', encoding='utf-8')

        r_u1 = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(unknown_wrap), 'confirm': False,
        })
        assert r_u1.status_code == 422
        assert r_u1.json()['errorCode'] == 'PENDING_CONFIRMATION'
        assert r_u1.json()['requiresConfirmation'] is True

        # RC7-03 contract: bare confirm=True without confirmationFingerprint must be rejected
        r_u2_bare = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(unknown_wrap), 'confirm': True,
        })
        assert r_u2_bare.status_code == 422
        assert r_u2_bare.json()['errorCode'] == 'PENDING_CONFIRMATION'
        fp_u1 = r_u1.json().get('confirmationFingerprint') or ''
        assert fp_u1

        r_u2 = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(unknown_wrap), 'confirm': True,
            'confirmationFingerprint': fp_u1,
        })
        assert r_u2.status_code == 200
        body = r_u2.json()
        assert body['configSaved'] is True
        inv = BC.resolve_agent_invocation('claude')
        assert inv.validation_status == 'valid_unverified'


# ===================================================================== P1-04
class TestP104RecordConsistencyGate:
    def test_release_gate_catches_stale_record_launcher_entry(self, tmp_path: Path):
        import zipfile
        from tools.build_installer import verify_release_artifacts, _sha256

        zip_path = tmp_path / 'AgentBench-1.1.5-win-x64.zip'
        setup_path = tmp_path / 'AgentBench-Setup-1.1.5-win-x64.exe'
        sums_path = tmp_path / 'SHA256SUMS.txt'
        setup_path.write_bytes(b'MZ' + b'\x00' * 100)

        with zipfile.ZipFile(zip_path, 'w') as zf:
            zf.writestr('install-manifest.json', json.dumps({'version': '1.1.5'}))
            for req in (
                'run_demo.py', 'backend_server.py', 'app/agent_registry.py', 'app/bench_core.py',
                'app/tls_http.py', 'app/agent_discovery/__init__.py', 'app/agent_discovery/resolver.py',
                'app/agent_discovery/validation.py', 'app/agent_discovery/catalog.py',
                'web/index.html', 'web/app.js', 'web/discovery.js', 'requirements.txt', 'version.py',
            ):
                zf.writestr(req, '# ok\n')
            zf.writestr(
                'python/Lib/site-packages/demo-1.0.dist-info/RECORD',
                'demo/__init__.py,sha256=abc,10\n../../bin/demo.exe,sha256=def,20\n',
            )
            zf.writestr('python/Lib/site-packages/demo/__init__.py', '')

        sums_path.write_text(
            f'{_sha256(setup_path)}  {setup_path.name}\n{_sha256(zip_path)}  {zip_path.name}\n',
            encoding='utf-8',
            newline='\n',
        )
        with pytest.raises(SystemExit) as ei:
            verify_release_artifacts(
                setup_path, zip_path, sums_path,
                expected_version='1.1.5', require_embedded_python=False,
            )
        assert 'RECORD' in str(ei.value)


