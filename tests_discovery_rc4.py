"""RC4 formal acceptance test suite covering P0-01, P0-02, P0-03, P0-04, and P1-02.

Run via:
    python -B -X utf8 -m pytest tests_discovery_rc4.py -v
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import textwrap
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / 'app'
for p in (str(ROOT), str(APP_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import agent_registry as AR
import bench_core as BC
from agent_discovery.models import (
    DiscoveryConfig,
    ManualPathValidationError,
    load_discovery_config,
    load_shared_state,
    save_discovery_config,
)
from agent_discovery.path_cache import clear_discovery_cache, load_discovery_cache
from agent_discovery.resolver import AgentDiscoveryService, discover_all
from agent_discovery.validation import inspect_cli_script, validate_manual_path
import backend_server


def _write_minimal_pe(path: Path) -> None:
    """Write a minimal valid DOS + PE + COFF + PE32+ Optional header."""
    import struct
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
    """Create a realistic Windows npm shim matching real VM Claude Code structure."""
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


def _make_cline_npm_shim(base: Path, *, create_target: bool = True) -> tuple[Path, Path]:
    shim = base / 'cline.cmd'
    target = base / 'node_modules' / 'cline' / 'bin' / 'cline.mjs'
    if create_target:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('#!/usr/bin/env node\nconsole.log("cline");\n', encoding='utf-8')
    shim.write_text(
        '@ECHO off\r\n'
        'SET dp0=%~dp0\r\n'
        'IF EXIST "%dp0%\\node.exe" (\r\n'
        '  SET "_prog=%dp0%\\node.exe"\r\n'
        ') ELSE (\r\n'
        '  SET "_prog=node"\r\n'
        ')\r\n'
        '"%_prog%" "%dp0%\\node_modules\\cline\\bin\\cline.mjs" %*\r\n',
        encoding='utf-8',
    )
    return shim, target


# ===================================================================== P0-01
class TestP001CliValidationAndInPlaceReplacement:
    def test_real_npm_dp0_and_tilde_dp0_with_spaces_and_cjk(self, tmp_path: Path):
        cjk_dir = tmp_path / '中文 目录 with spaces'
        cjk_dir.mkdir(parents=True)
        shim1, target1 = _make_real_claude_npm_shim(cjk_dir, use_dp0_var=True, create_target=True)
        insp = inspect_cli_script(shim1)
        assert insp.is_valid_script is True
        assert insp.target_exists is True
        assert Path(insp.resolved_target).resolve() == target1.resolve()
        out = validate_manual_path('claude', 'cli', shim1)
        assert out.ok is True
        assert out.validation_status == 'verified'

        sub2 = tmp_path / 'tilde_form'
        sub2.mkdir()
        shim2, _ = _make_real_claude_npm_shim(sub2, use_dp0_var=False, create_target=True)
        out2 = validate_manual_path('claude', 'cli', shim2)
        assert out2.ok is True
        assert out2.validation_status == 'verified'

    def test_broken_npm_shim_both_forms_rejected(self, tmp_path: Path):
        for flag in (True, False):
            d = tmp_path / f'broken_{flag}'
            d.mkdir()
            shim, _ = _make_real_claude_npm_shim(d, use_dp0_var=flag, create_target=False)
            out = validate_manual_path('claude', 'cli', shim)
            assert out.ok is False
            assert out.error_code == 'CLI_SHIM_TARGET_MISSING'
            assert out.validation_status in ('broken_shim', 'path_invalid')

    def test_inplace_plain_text_empty_and_cross_product_blocked_before_invocation(self, tmp_path: Path, monkeypatch):
        home = tmp_path / 'home'
        home.mkdir()
        shim_dir = tmp_path / 'npm'
        shim_dir.mkdir()
        shim, target = _make_real_claude_npm_shim(shim_dir, use_dp0_var=True, create_target=True)

        # Also put another valid claude.cmd on PATH to verify NO silent fallback happens
        fallback_dir = tmp_path / 'path_fallback'
        fallback_dir.mkdir()
        _make_real_claude_npm_shim(fallback_dir, use_dp0_var=True, create_target=True)
        monkeypatch.setenv('PATH', str(fallback_dir) + os.pathsep + os.environ.get('PATH', ''))

        svc = AgentDiscoveryService(home=home)
        monkeypatch.setattr(AR, 'USER_HOME', home)
        monkeypatch.setattr(AR, 'get_discovery_service', lambda: svc)
        monkeypatch.setattr(AR, '_UNIFIED_RESULT', None)
        svc.set_manual_path('claude', 'cli', str(shim))

        # C01: valid CLI resolves cleanly
        inv = BC.resolve_agent_invocation('claude')
        assert Path(inv.executable).resolve() == shim.resolve()
        assert inv.validation_status == 'verified'

        # C04: in-place replacement with plain text -> MUST reject, NO fallback
        shim.write_text('nothing\r\n', encoding='utf-8')
        inv_txt = BC.resolve_agent_invocation('claude')
        assert inv_txt.failure_code == 'MANUAL_PATH_INVALID'
        assert inv_txt.executable == ''

        # C08: empty file -> MUST reject
        shim.write_text('', encoding='utf-8')
        inv_empty = BC.resolve_agent_invocation('claude')
        assert inv_empty.failure_code == 'MANUAL_PATH_INVALID'
        assert inv_empty.executable == ''

        # C05: in-place replacement with Cline shim -> MUST reject with MANUAL_IDENTITY_MISMATCH
        cline_shim, _ = _make_cline_npm_shim(shim_dir, create_target=True)
        shim.write_text(cline_shim.read_text(encoding='utf-8'), encoding='utf-8')
        inv_cross = BC.resolve_agent_invocation('claude')
        assert inv_cross.failure_code == 'MANUAL_IDENTITY_MISMATCH'
        assert inv_cross.executable == ''

        # C06: in-place broken npm shim target -> MUST reject with CLI_SHIM_TARGET_MISSING
        _make_real_claude_npm_shim(shim_dir, use_dp0_var=True, create_target=False)
        target.unlink()
        inv_broken = BC.resolve_agent_invocation('claude')
        assert inv_broken.failure_code == 'CLI_SHIM_TARGET_MISSING'
        assert inv_broken.executable == ''

        # C12: legitimate software upgrade (valid target restored) -> works again
        _make_real_claude_npm_shim(shim_dir, use_dp0_var=True, create_target=True)
        inv2 = BC.resolve_agent_invocation('claude')
        assert inv2.failure_code == ''
        assert Path(inv2.executable).resolve() == shim.resolve()
        assert inv2.validation_status == 'verified'

        # C02: deleted manual CLI without rescan -> MUST reject, NO fallback to PATH
        shim.unlink()
        inv_del = BC.resolve_agent_invocation('claude')
        assert inv_del.failure_code == 'MANUAL_PATH_NOT_FOUND'
        assert inv_del.executable == ''

    def test_missing_node_runtime_detected(self, tmp_path: Path):
        js_entry = tmp_path / 'claude.mjs'
        js_entry.write_text('console.log("claude");\n', encoding='utf-8')
        out = validate_manual_path('claude', 'cli', js_entry, which_fn=lambda _cmd: None)
        assert out.validation_status in ('missing_runtime', 'runtime_missing')
        assert out.runtime_required.lower().startswith('node')
        assert out.runtime_available is False


# ===================================================================== P0-02
class TestP002CrossProductIdentityHttp:
    def _make_client(self, tmp_path: Path, monkeypatch) -> tuple[TestClient, Path]:
        home = tmp_path / 'home'
        home.mkdir()
        svc = AgentDiscoveryService(home=home)
        monkeypatch.setattr(AR, 'USER_HOME', home)
        monkeypatch.setattr(AR, 'get_discovery_service', lambda: svc)
        monkeypatch.setattr(AR, '_UNIFIED_RESULT', None)
        monkeypatch.setattr(AR, '_DISCOVERED', dict(AR._DISCOVERED))
        state = backend_server.BenchBackendState(
            use_live_host=True, auto_weather=False, allow_geo_sync=False,
        )
        # Keep tests fast by not spawning background monitors
        state.stop()
        app = backend_server.create_app(state)
        return TestClient(app), home

    def test_cross_product_cli_rejected_422_even_with_confirm(self, tmp_path: Path, monkeypatch):
        client, home = self._make_client(tmp_path, monkeypatch)
        npm_dir = tmp_path / 'npm'
        npm_dir.mkdir()
        cline_shim, _ = _make_cline_npm_shim(npm_dir, create_target=True)

        # 1) /api/discovery/manual-path without confirm -> 422 IDENTITY_MISMATCH
        r1 = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(cline_shim), 'confirm': False,
        })
        assert r1.status_code == 422
        body1 = r1.json()
        assert body1['errorCode'] == 'IDENTITY_MISMATCH'
        assert body1['configSaved'] is False
        assert body1['requiresConfirmation'] is False

        # 2) /api/discovery/manual-path WITH confirm=True -> STILL 422 IDENTITY_MISMATCH
        r2 = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(cline_shim), 'confirm': True,
        })
        assert r2.status_code == 422
        assert r2.json()['errorCode'] == 'IDENTITY_MISMATCH'
        assert r2.json()['configSaved'] is False

        # 3) Legacy /api/agents/cli-path -> 422 IDENTITY_MISMATCH
        r3 = client.post(
            '/api/agents/cli-path',
            headers={'X-Bench-Fingerprint': '1'},
            json={'agent': 'claude', 'path': str(cline_shim)},
        )
        assert r3.status_code == 422
        assert r3.json()['errorCode'] == 'IDENTITY_MISMATCH'

        # Verify config was never polluted
        cfg = load_discovery_config(home)
        assert 'claude' not in cfg.manual_cli_paths

    def test_unknown_custom_wrapper_requires_confirm_and_stays_valid_unverified(self, tmp_path: Path, monkeypatch):
        client, home = self._make_client(tmp_path, monkeypatch)
        wrapper_dir = tmp_path / 'custom'
        wrapper_dir.mkdir()
        real_exe = wrapper_dir / 'my_internal_runner.exe'
        _write_minimal_pe(real_exe)
        wrapper = wrapper_dir / 'my_custom_wrapper.cmd'
        wrapper.write_text('@ECHO off\r\n"%~dp0\\my_internal_runner.exe" %*\r\n', encoding='utf-8')

        # Without confirm -> 422 PENDING_CONFIRMATION
        r1 = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(wrapper), 'confirm': False,
        })
        assert r1.status_code == 422
        body1 = r1.json()
        assert body1['errorCode'] == 'PENDING_CONFIRMATION'
        assert body1['requiresConfirmation'] is True
        assert body1['configSaved'] is False

        # RC7-03 contract: bare confirm=True without confirmationFingerprint must be rejected
        r2_bare = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(wrapper), 'confirm': True,
        })
        assert r2_bare.status_code == 422
        assert r2_bare.json()['errorCode'] == 'PENDING_CONFIRMATION'
        fp1 = body1.get('confirmationFingerprint') or ''
        assert fp1

        # With confirm=True AND original confirmationFingerprint -> saved, stays valid_unverified (NEVER verified)
        r2 = client.post('/api/discovery/manual-path', json={
            'agentId': 'claude', 'channel': 'cli', 'path': str(wrapper), 'confirm': True,
            'confirmationFingerprint': fp1,
        })
        assert r2.status_code == 200
        assert r2.json()['configSaved'] is True
        inv = BC.resolve_agent_invocation('claude')
        assert Path(inv.executable).resolve() == wrapper.resolve()
        assert inv.validation_status == 'valid_unverified'


# ===================================================================== P0-03 & P0-04
class TestP003AndP004CrossProcessAndSingleAgentConsistency:
    def test_same_process_rescan_false_then_single_agent_forces_full_scan(self, tmp_path: Path):
        home = tmp_path / 'home'
        home.mkdir()
        pdir = tmp_path / 'portable'
        (pdir / 'Cursor').mkdir(parents=True)
        _write_minimal_pe(pdir / 'Cursor' / 'Cursor.exe')

        svc = AgentDiscoveryService(home=home)
        svc.update_config(sources={k: (k == 'custom_scan_dirs') for k in svc.get_config().sources})
        svc.add_scan_dir(str(pdir), max_depth=3, enabled=True)
        r1 = svc.scan(use_cache=False)
        assert r1.installations['cursor'].installed is True

        # Remove scan dir WITHOUT rescanning (simulates rescan=false), then trigger single-agent refresh for 'dsh'
        svc.remove_scan_dir(str(pdir))
        r2 = svc.scan(use_cache=True, agent_id='dsh')
        assert r2.committed is True
        assert r2.installations['cursor'].installed is False
        assert r2.config_revision == load_discovery_config(home).config_revision

    def test_multiprocess_stress_20_rounds_no_corruption_or_resurrection(self, tmp_path: Path):
        home = tmp_path / 'home'
        home.mkdir()
        pdir = tmp_path / 'portable'
        (pdir / 'Cursor').mkdir(parents=True)
        _write_minimal_pe(pdir / 'Cursor' / 'Cursor.exe')

        svc = AgentDiscoveryService(home=home)
        svc.update_config(sources={k: (k == 'custom_scan_dirs') for k in svc.get_config().sources})
        svc.add_scan_dir(str(pdir), max_depth=3, enabled=True)
        svc.scan(use_cache=False)

        worker_code = textwrap.dedent("""
            import json, random, sys
            from pathlib import Path
            sys.path.insert(0, sys.argv[1])
            from agent_discovery.resolver import AgentDiscoveryService
            home = Path(sys.argv[2])
            pdir = sys.argv[3]
            op = sys.argv[4]
            svc = AgentDiscoveryService(home=home)
            if op == 'scan':
                r = svc.scan(use_cache=True)
                print(json.dumps({'op': op, 'committed': r.committed, 'rev': r.config_revision}))
            elif op == 'single':
                r = svc.scan(use_cache=True, agent_id='dsh')
                print(json.dumps({'op': op, 'committed': r.committed, 'rev': r.config_revision}))
            elif op == 'clear':
                svc.clear_cache()
                print(json.dumps({'op': op, 'ok': True}))
            elif op == 'toggle':
                cfg = svc.get_config()
                if cfg.scan_dirs:
                    svc.remove_scan_dir(pdir)
                else:
                    svc.add_scan_dir(pdir, max_depth=3, enabled=True)
                print(json.dumps({'op': op, 'rev': svc.get_config().config_revision}))
        """)
        ops = ['scan', 'single', 'clear', 'toggle']
        rng = random.Random(20261224)
        for _ in range(20):
            batch = [rng.choice(ops) for _ in range(3)]
            procs = [
                subprocess.Popen(
                    [sys.executable, '-B', '-X', 'utf8', '-c', worker_code, str(APP_DIR), str(home), str(pdir), op],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                for op in batch
            ]
            for p in procs:
                out, err = p.communicate(timeout=30)
                assert p.returncode == 0, f'Worker failed: {err}'
                json.loads(out.strip().splitlines()[-1])

        # Final invariant check: all JSON files valid, shared state consistent, final scan matches config
        cfg = load_discovery_config(home)
        shared = load_shared_state(home)
        assert shared['configRevision'] >= cfg.config_revision
        final = svc.scan(use_cache=False)
        assert final.committed is True
        expected_cursor = bool(cfg.scan_dirs)
        assert final.installations['cursor'].installed is expected_cursor


# ===================================================================== P1-02
class TestP102ReleaseGatePortability:
    def test_release_gate_rejects_launcher_and_host_path_leak(self, tmp_path: Path):
        from tools.build_installer import verify_release_artifacts, _sha256

        zip_path = tmp_path / 'AgentBench-1.1.5-win-x64.zip'
        setup_path = tmp_path / 'AgentBench-Setup-1.1.5-win-x64.exe'
        sums_path = tmp_path / 'SHA256SUMS.txt'
        setup_path.write_bytes(b'MZ' + b'\x00' * 100)

        with ZipFile(zip_path, 'w') as zf:
            zf.writestr('install-manifest.json', json.dumps({'version': '1.1.5'}))
            for req in (
                'run_demo.py', 'backend_server.py', 'app/agent_registry.py', 'app/bench_core.py',
                'app/tls_http.py', 'app/agent_discovery/__init__.py', 'app/agent_discovery/resolver.py',
                'app/agent_discovery/validation.py', 'app/agent_discovery/catalog.py',
                'web/index.html', 'web/app.js', 'web/discovery.js', 'requirements.txt', 'version.py',
            ):
                zf.writestr(req, '# ok\n')
            # Inject a leaked pip launcher exe embedding host USERPROFILE
            host_user = os.environ.get('USERPROFILE') or str(Path.home())
            zf.writestr(
                'python/Lib/site-packages/bin/uvicorn.exe',
                b'MZ' + f'#!{host_user}\\python.exe\r\n'.encode('utf-8'),
            )

        sums_path.write_text(
            f'{_sha256(setup_path)}  {setup_path.name}\n{_sha256(zip_path)}  {zip_path.name}\n',
            encoding='utf-8',
            newline='\n',
        )
        with pytest.raises(SystemExit) as ei:
            verify_release_artifacts(setup_path, zip_path, sums_path, expected_version='1.1.5', require_embedded_python=False)
        msg = str(ei.value)
        assert 'Non-portable pip launcher binaries' in msg
        assert 'Host/staging path leaked' in msg
