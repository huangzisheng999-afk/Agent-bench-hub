"""Formal regression tests for AgentBench 1.1.5 RC3 (P0-01, P0-02, P0-03, P1-01, P1-02)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import threading
import time
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import agent_registry as AR
import bench_core as BC
import probe_runner as PR
from agent_discovery import (
    AgentDiscoveryService,
    DiscoveryConfig,
    ScanDirConfig,
    ValidationStatus,
    discover_all,
)
from agent_discovery.catalog import build_agent_catalog
from agent_discovery.models import load_discovery_config, save_discovery_config
from agent_discovery.path_cache import load_discovery_cache
from agent_discovery.validation import PEVersionInfo
import agent_discovery.resolver as R
from tests_universal_discovery import _minimal_pe_bytes, _mk_cmd_shim, _mk_exe


def _disabled_config(**kwargs: Any) -> DiscoveryConfig:
    cfg = DiscoveryConfig(**kwargs)
    cfg.sources = dict.fromkeys(cfg.sources, False)
    return cfg


def _mk_dll(path: Path) -> Path:
    """Build a structurally valid PE with IMAGE_FILE_DLL (0x2000) set."""
    e_lfanew = 0x80
    buf = bytearray(512)
    buf[0:2] = b'MZ'
    struct.pack_into('<I', buf, 0x3C, e_lfanew)
    buf[e_lfanew:e_lfanew + 4] = b'PE\x00\x00'
    struct.pack_into('<HHIIIHH', buf, e_lfanew + 4, 0x8664, 1, 0, 0, 0, 0x00F0, 0x2002)
    struct.pack_into('<H', buf, e_lfanew + 24, 0x020B)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))
    return path


# ===========================================================================
# P0-01 & P1-02: Strict Manual CLI Lock, Live Re-Validation & No Fallback
# ===========================================================================

class TestP001ManualCliStrictLock:
    """Manual CLI moved/deleted/replaced without rescan must NEVER silently fall back."""

    def test_manual_cli_deleted_without_rescan_never_falls_back(self, tmp_path: Path):
        h = tmp_path
        cli = _mk_exe(h / '.local/bin/claude.exe')
        alt = _mk_exe(h / 'other/claude.exe')
        prompt = h / 'prompt.txt'
        prompt.write_text('probe', encoding='utf-8')
        cfg_dir = h / 'cfg'
        cfg_dir.mkdir()

        cfg = _disabled_config(manual_cli_paths={'claude': str(cli)})
        save_discovery_config(cfg, h)
        svc = AgentDiscoveryService(home=h)
        res = discover_all(home=h, config=cfg, process_path='', use_cache=False, save_cache=False)

        with (
            patch.object(AR, '_UNIFIED_RESULT', res),
            patch.object(AR, 'get_discovery_service', return_value=svc),
            patch.object(AR, 'USER_HOME', h),
            patch.object(BC, 'USER_HOME', h),
            patch.object(BC.shutil, 'which', return_value=str(alt)),
            patch.object(PR.shutil, 'which', return_value=str(alt)),
        ):
            # 1. Valid manual CLI -> uses exact manual file
            args, _env = BC.command_for('claude', cfg_dir, prompt, 'sess-1', True)
            assert Path(args[0]).resolve() == cli.resolve()
            assert Path(PR._resolve_cli_exe('claude')).resolve() == cli.resolve()
            inv = BC.resolve_cli_invocation('claude')
            assert inv.executable and Path(inv.executable).resolve() == cli.resolve()

            # 2. Delete file WITHOUT rescanning -> MUST refuse, never fall back to alt!
            cli.unlink()
            with pytest.raises(FileNotFoundError):
                BC.command_for('claude', cfg_dir, prompt, 'sess-2', True)
            assert PR._resolve_cli_exe('claude') is None
            inv_after = BC.resolve_cli_invocation('claude')
            assert not inv_after.executable
            assert inv_after.failure_code in ('MANUAL_PATH_NOT_FOUND', 'MANUAL_PATH_MOVED')

    def test_manual_cli_moved_without_rescan_never_falls_back(self, tmp_path: Path):
        h = tmp_path
        cli = _mk_cmd_shim(h / 'dispatch/chosen.cmd', '@echo off\r\necho ok\r\n')
        alt = _mk_cmd_shim(h / 'npm/claude.cmd', '@echo off\r\necho alt\r\n')
        prompt = h / 'prompt.txt'
        prompt.write_text('probe', encoding='utf-8')
        cfg_dir = h / 'cfg'
        cfg_dir.mkdir()

        cfg = _disabled_config(manual_cli_paths={'claude': str(cli)})
        save_discovery_config(cfg, h)
        svc = AgentDiscoveryService(home=h)
        res = discover_all(home=h, config=cfg, process_path='', use_cache=False, save_cache=False)

        with (
            patch.object(AR, '_UNIFIED_RESULT', res),
            patch.object(AR, 'get_discovery_service', return_value=svc),
            patch.object(AR, 'USER_HOME', h),
            patch.object(BC, 'USER_HOME', h),
            patch.object(BC.shutil, 'which', return_value=str(alt)),
            patch.object(PR.shutil, 'which', return_value=str(alt)),
        ):
            cli.rename(h / 'dispatch/moved.cmd')
            with pytest.raises(FileNotFoundError):
                BC.command_for('claude', cfg_dir, prompt, 'sess-3', True)
            assert PR._resolve_cli_exe('claude') is None

    def test_manual_cli_replaced_with_plain_text_rejected_at_invoke_time(self, tmp_path: Path):
        h = tmp_path
        cli = _mk_exe(h / 'bin/claude.exe')
        alt = _mk_exe(h / 'other/claude.exe')
        prompt = h / 'prompt.txt'
        prompt.write_text('probe', encoding='utf-8')
        cfg_dir = h / 'cfg'
        cfg_dir.mkdir()

        cfg = _disabled_config(manual_cli_paths={'claude': str(cli)})
        save_discovery_config(cfg, h)
        svc = AgentDiscoveryService(home=h)
        res = discover_all(home=h, config=cfg, process_path='', use_cache=False, save_cache=False)

        with (
            patch.object(AR, '_UNIFIED_RESULT', res),
            patch.object(AR, 'get_discovery_service', return_value=svc),
            patch.object(AR, 'USER_HOME', h),
            patch.object(BC, 'USER_HOME', h),
            patch.object(BC.shutil, 'which', return_value=str(alt)),
            patch.object(PR.shutil, 'which', return_value=str(alt)),
        ):
            # Overwrite valid exe with plain text without rescanning
            cli.write_bytes(b'not a real pe executable anymore')
            with pytest.raises(FileNotFoundError):
                BC.command_for('claude', cfg_dir, prompt, 'sess-4', True)
            assert PR._resolve_cli_exe('claude') is None

    def test_all_sources_disabled_never_bypasses_via_legacy_which(self, tmp_path: Path):
        """P1-02: When all discovery sources are disabled and no manual path exists, never fall back to PATH."""
        h = tmp_path
        alt = _mk_exe(h / 'path_dir/claude.exe')
        prompt = h / 'prompt.txt'
        prompt.write_text('probe', encoding='utf-8')
        cfg_dir = h / 'cfg'
        cfg_dir.mkdir()

        cfg = _disabled_config()
        save_discovery_config(cfg, h)
        svc = AgentDiscoveryService(home=h)
        res = discover_all(home=h, config=cfg, process_path='', use_cache=False, save_cache=False)
        assert res.installations['claude'].has_cli is False

        with (
            patch.object(AR, '_UNIFIED_RESULT', res),
            patch.object(AR, 'get_discovery_service', return_value=svc),
            patch.object(AR, 'USER_HOME', h),
            patch.object(BC, 'USER_HOME', h),
            patch.object(BC.shutil, 'which', return_value=str(alt)),
            patch.object(PR.shutil, 'which', return_value=str(alt)),
        ):
            with pytest.raises(FileNotFoundError):
                BC.command_for('claude', cfg_dir, prompt, 'sess-5', True)
            assert PR._resolve_cli_exe('claude') is None
            inv = BC.resolve_cli_invocation('claude')
            assert not inv.executable
            assert inv.failure_code in ('DISCOVERY_SOURCE_DISABLED', 'CLI_NOT_DISCOVERED')

    def test_clearing_manual_override_restores_auto_discovery(self, tmp_path: Path):
        h = tmp_path
        cli_a = _mk_exe(h / 'manual/claude.exe')
        cli_b = _mk_exe(h / 'auto/claude.exe')
        cfg = _disabled_config(manual_cli_paths={'claude': str(cli_a)})
        cfg.sources['cli_env_path'] = True
        save_discovery_config(cfg, h)
        svc = AgentDiscoveryService(home=h)

        # Clear manual override
        svc.set_manual_path('claude', 'cli', '')
        res = discover_all(home=h, config=svc.get_config(), process_path=str(cli_b.parent), use_cache=False, save_cache=False)
        inst = res.installations['claude']
        assert inst.has_cli is True
        assert Path(inst.cli_exe).resolve() == cli_b.resolve()
        assert inst.manual_override['cli'] is False


# ===========================================================================
# P0-02: Unified Manual Path, File Type, Product Identity & Channel Validation
# ===========================================================================

class TestP002ManualIdentityAndChannelValidation:
    """Manual paths must pass file type, PE structure, product identity, and GUI/CLI separation."""

    @pytest.mark.parametrize('filename,content', [
        ('notes.txt', b'notes, not an application'),
        ('setup.txt', b'install log'),
        ('readme.md', b'# hello'),
        ('config.json', b'{"a": 1}'),
        ('icon.png', b'\x89PNG\r\n\x1a\nfake'),
        ('Cursor.exe', b'plain text pretending to be exe'),
        ('mz_only.exe', b'MZ' + b'\x00' * 120),
        ('truncated.exe', b'MZ' + b'\x00' * 30),
    ])
    def test_invalid_desktop_file_types_rejected_at_save_and_discover(
        self, tmp_path: Path, filename: str, content: bytes
    ):
        h = tmp_path
        svc = AgentDiscoveryService(home=h)
        bad = h / filename
        bad.write_bytes(content)

        # 1. Rejected at save time
        with pytest.raises(ValueError):
            svc.set_manual_path('cursor', 'desktop', str(bad))
        assert 'cursor' not in svc.get_config().manual_desktop_paths

        # 2. Even if written directly to config on disk, discover_all rejects it
        cfg = _disabled_config(manual_desktop_paths={'cursor': str(bad)})
        res = discover_all(home=h, config=cfg, use_cache=False, save_cache=False)
        inst = res.installations['cursor']
        assert inst.has_desktop is False
        assert inst.installed is False
        assert inst.desktop_status in (
            ValidationStatus.INVALID_FILE_TYPE.value,
            ValidationStatus.INVALID_EXECUTABLE.value,
            ValidationStatus.PATH_INVALID.value,
        )

    def test_dll_rejected_as_desktop_executable(self, tmp_path: Path):
        h = tmp_path
        dll = _mk_dll(h / 'Cursor.exe')
        svc = AgentDiscoveryService(home=h)
        with pytest.raises(ValueError):
            svc.set_manual_path('cursor', 'desktop', str(dll))

    def test_wrong_product_qoder_rejected_as_cursor_desktop(self, tmp_path: Path):
        h = tmp_path
        qoder = _mk_exe(h / 'Qoder/Qoder.exe')
        qoder_pe = PEVersionInfo(
            product_name='Qoder',
            company_name='Alibaba',
            file_description='Qoder IDE',
            original_filename='Qoder.exe',
            is_pe=True,
        )
        cfg = _disabled_config(manual_desktop_paths={'cursor': str(qoder)})
        res = discover_all(
            home=h,
            config=cfg,
            pe_reader=lambda _p: qoder_pe,
            use_cache=False,
            save_cache=False,
        )
        inst = res.installations['cursor']
        assert inst.has_desktop is False
        assert inst.installed is False
        assert inst.desktop_status == ValidationStatus.IDENTITY_MISMATCH.value

    def test_dsh_tauri_rejected_as_dsh_desktop(self, tmp_path: Path):
        h = tmp_path
        tauri = _mk_exe(h / 'dsh-tauri/deepseek-harness-desktop.exe')
        tauri_pe = PEVersionInfo(
            product_name='DSH Tauri',
            file_description='DeepSeek Harness Tauri Desktop',
            original_filename='deepseek-harness-desktop.exe',
            is_pe=True,
        )
        cfg = _disabled_config(manual_desktop_paths={'dsh': str(tauri)})
        res = discover_all(
            home=h,
            config=cfg,
            pe_reader=lambda _p: tauri_pe,
            use_cache=False,
            save_cache=False,
        )
        inst = res.installations['dsh']
        assert inst.has_desktop is False
        assert inst.desktop_status == ValidationStatus.IDENTITY_MISMATCH.value

    def test_same_gui_exe_cannot_be_verified_as_both_desktop_and_cli(self, tmp_path: Path):
        h = tmp_path
        cursor_exe = _mk_exe(h / 'Cursor/Cursor.exe')
        (h / 'Cursor/resources').mkdir(parents=True, exist_ok=True)
        cursor_pe = PEVersionInfo(
            product_name='Cursor',
            company_name='Anysphere',
            original_filename='Cursor.exe',
            is_pe=True,
        )
        cfg = _disabled_config(
            manual_desktop_paths={'cursor': str(cursor_exe)},
            manual_cli_paths={'cursor': str(cursor_exe)},
        )
        res = discover_all(
            home=h,
            config=cfg,
            pe_reader=lambda _p: cursor_pe,
            use_cache=False,
            save_cache=False,
        )
        inst = res.installations['cursor']
        assert inst.has_desktop is True
        assert inst.has_cli is False
        assert inst.cli_status == ValidationStatus.CHANNEL_MISMATCH.value

    def test_invalid_manual_submission_preserves_previous_valid_config(self, tmp_path: Path):
        h = tmp_path
        valid_cursor = _mk_exe(h / 'Cursor/Cursor.exe')
        bad_txt = h / 'notes.txt'
        bad_txt.write_text('not an exe', encoding='utf-8')
        svc = AgentDiscoveryService(home=h)

        svc.set_manual_path('cursor', 'desktop', str(valid_cursor))
        assert svc.get_config().manual_desktop_paths['cursor'] == str(valid_cursor)

        with pytest.raises(ValueError):
            svc.set_manual_path('cursor', 'desktop', str(bad_txt))

        # Previous valid config MUST remain untouched!
        assert svc.get_config().manual_desktop_paths['cursor'] == str(valid_cursor)


# ===========================================================================
# P0-03 & P1-01: Concurrency, Config/Cache Consistency & Single-Agent Rescan
# ===========================================================================

class TestP003ConcurrencyAndCacheConsistency:
    """User config mutations & cache clears must never be overwritten by stale scans."""

    def test_remove_scan_dir_during_scan_never_resurrects_dir(self, tmp_path: Path):
        h = tmp_path
        folder = h / 'portable'
        _mk_exe(folder / 'Cursor/Cursor.exe')
        svc = AgentDiscoveryService(home=h)
        cfg = _disabled_config()
        save_discovery_config(cfg, h)

        saved_discover = R.discover_all
        started = threading.Event()
        resume = threading.Event()

        def slow_discover(**kw: Any):
            started.set()
            assert resume.wait(5)
            return saved_discover(**kw)

        svc.add_scan_dir(str(folder))
        with patch.object(R, 'discover_all', side_effect=slow_discover):
            th = threading.Thread(target=svc.scan)
            th.start()
            assert started.wait(5)

            svc.remove_scan_dir(str(folder))
            assert len(svc.get_config().scan_dirs) == 0

            resume.set()
            th.join(timeout=10)

        # After stale scan finishes, scan_dirs MUST still be 0!
        assert len(svc.get_config().scan_dirs) == 0

    def test_clear_cache_during_scan_never_repopulates_cache(self, tmp_path: Path):
        h = tmp_path
        folder = h / 'portable'
        _mk_exe(folder / 'Cursor/Cursor.exe')
        svc = AgentDiscoveryService(home=h)
        cfg = _disabled_config()
        save_discovery_config(cfg, h)

        saved_discover = R.discover_all
        started = threading.Event()
        resume = threading.Event()

        def slow_discover(**kw: Any):
            started.set()
            assert resume.wait(5)
            return saved_discover(**kw)

        svc.add_scan_dir(str(folder))
        with patch.object(R, 'discover_all', side_effect=slow_discover):
            th = threading.Thread(target=svc.scan)
            th.start()
            assert started.wait(5)

            svc.clear_cache()
            assert len(load_discovery_cache(h)) == 0

            resume.set()
            th.join(timeout=10)

        # After stale scan finishes, disk cache MUST remain empty and snapshot None!
        assert len(load_discovery_cache(h)) == 0
        assert svc._result is None

    def test_single_agent_rescan_without_snapshot_builds_full_catalog(self, tmp_path: Path):
        """P1-01: Targeted scan after clear_cache must NOT shrink snapshot to 1 agent."""
        h = tmp_path
        svc = AgentDiscoveryService(home=h)
        save_discovery_config(_disabled_config(), h)
        svc.clear_cache()

        res = svc.scan(agent_id='dsh')
        catalog_len = len(build_agent_catalog())
        assert len(res.installations) == catalog_len
        assert 'dsh' in res.installations
        assert 'dsh-tauri' in res.installations

    def test_20x_concurrency_stress_config_and_cache_consistency(self, tmp_path: Path):
        """20-iteration stress test for remove/add/clear/cancel/out-of-order scans."""
        from agent_discovery.models import DiscoveryResult

        h = tmp_path
        folder = h / 'portable'
        _mk_exe(folder / 'Cursor/Cursor.exe')
        svc = AgentDiscoveryService(home=h)
        save_discovery_config(_disabled_config(), h)

        for i in range(20):
            started = threading.Event()
            resume = threading.Event()

            def slow_discover(**kw: Any):
                started.set()
                resume.wait(2.0)
                return DiscoveryResult(
                    installations={},
                    stats={},
                    scanned_at='2026-12-23T00:00:00Z',
                    duration_ms=1,
                    generation=int(kw.get('generation', 0)),
                )

            svc.add_scan_dir(str(folder))
            with patch.object(R, 'discover_all', side_effect=slow_discover):
                th = threading.Thread(target=svc.scan)
                th.start()
                assert started.wait(3.0), f'iter {i}: scan did not start'
                if i % 2 == 0:
                    svc.remove_scan_dir(str(folder))
                    resume.set()
                    th.join(timeout=5.0)
                    assert len(svc.get_config().scan_dirs) == 0, f'iter {i}: dir resurrected'
                else:
                    svc.clear_cache()
                    resume.set()
                    th.join(timeout=5.0)
                    assert len(load_discovery_cache(h)) == 0, f'iter {i}: cache repopulated'
                    assert svc._result is None, f'iter {i}: stale snapshot applied'
                    svc.remove_scan_dir(str(folder))

    def test_out_of_order_old_scan_cannot_overwrite_newer_scan(self, tmp_path: Path):
        from agent_discovery.models import DiscoveryResult

        h = tmp_path
        svc = AgentDiscoveryService(home=h)
        save_discovery_config(_disabled_config(), h)

        first_started = threading.Event()
        first_resume = threading.Event()
        calls = {'n': 0}

        def staggered(**kw: Any):
            calls['n'] += 1
            if calls['n'] == 1:
                first_started.set()
                assert first_resume.wait(5.0)
            return DiscoveryResult(
                installations={},
                stats={},
                scanned_at='2026-12-23T00:00:00Z',
                duration_ms=1,
                generation=int(kw.get('generation', 0)),
            )

        with patch.object(R, 'discover_all', side_effect=staggered):
            t1 = threading.Thread(target=svc.scan)
            t1.start()
            assert first_started.wait(5.0)

            res2 = svc.scan()
            gen2 = res2.generation

            first_resume.set()
            t1.join(timeout=5.0)

        assert svc._result is not None
        assert svc._result.generation == gen2


# ===========================================================================
# P0-02 API & P1-03 Invocation Consistency
# ===========================================================================

class TestP002ApiAndP103InvocationConsistency:
    """HTTP API structured 422 errors, confirmation flow, and CLI invocation consistency."""

    def test_api_manual_path_returns_422_and_preserves_valid_config(self, tmp_path: Path):
        import backend_server as BS

        h = tmp_path
        valid_cursor = _mk_exe(h / 'Cursor/Cursor.exe')
        bad_txt = h / 'notes.txt'
        bad_txt.write_text('not an exe', encoding='utf-8')
        svc = AgentDiscoveryService(home=h)
        save_discovery_config(_disabled_config(), h)

        state = BS.BenchBackendState(
            use_live_host=False,
            initial_season='winter',
            initial_weather='snowy',
            auto_weather=False,
            allow_geo_sync=False,
            installed=True,
        )
        state.use_live_host = True
        state.AR = AR
        prev_discovered = dict(getattr(AR, '_DISCOVERED', {}) or {})
        prev_unified = getattr(AR, '_UNIFIED_RESULT', None)
        try:
            with (
                patch.object(AR, 'get_discovery_service', return_value=svc),
                patch.object(AR, 'USER_HOME', h),
            ):
                with TestClient(BS.create_app(state)) as client:
                    ok_res = client.post('/api/discovery/manual-path', json={
                        'agentId': 'cursor',
                        'channel': 'desktop',
                        'path': str(valid_cursor),
                    })
                    assert ok_res.status_code == 200
                    assert ok_res.json().get('ok') is True

                    bad_res = client.post('/api/discovery/manual-path', json={
                        'agentId': 'cursor',
                        'channel': 'desktop',
                        'path': str(bad_txt),
                    })
                    assert bad_res.status_code == 422
                    payload = bad_res.json()
                    assert payload['ok'] is False
                    assert payload['errorCode'] == 'INVALID_FILE_TYPE'
                    assert payload['validationStatus'] == ValidationStatus.INVALID_FILE_TYPE.value
                    assert svc.get_config().manual_desktop_paths['cursor'] == str(valid_cursor)
        finally:
            state.stop()
            AR._DISCOVERED = prev_discovered
            AR._UNIFIED_RESULT = prev_unified

    def test_broken_npm_cmd_shim_fails_with_missing_runtime(self, tmp_path: Path):
        h = tmp_path
        shim = _mk_cmd_shim(
            h / 'bin/claude.cmd',
            '@echo off\r\nnode "%~dp0\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n',
        )
        cfg = _disabled_config(manual_cli_paths={'claude': str(shim)})
        save_discovery_config(cfg, h)
        svc = AgentDiscoveryService(home=h)
        res = discover_all(home=h, config=cfg, process_path='', use_cache=False, save_cache=False)

        with (
            patch.object(AR, '_UNIFIED_RESULT', res),
            patch.object(AR, 'get_discovery_service', return_value=svc),
            patch.object(AR, 'USER_HOME', h),
            patch.object(BC, 'USER_HOME', h),
        ):
            inv = BC.resolve_agent_invocation('claude', 'cli', purpose='benchmark')
            assert not inv.executable
            assert inv.validation_status in (
                ValidationStatus.MISSING_RUNTIME.value,
                ValidationStatus.PATH_INVALID.value,
            )
            assert inv.manual_override is True

    def test_valid_extensionless_and_cjs_cli_accepted(self, tmp_path: Path):
        h = tmp_path
        extless = h / 'bin/claude'
        extless.parent.mkdir(parents=True, exist_ok=True)
        extless.write_text('#!/usr/bin/env bash\necho claude\n', encoding='utf-8')
        cjs = h / 'bin/qodercli.cjs'
        cjs.write_text('console.log("qodercli");\n', encoding='utf-8')

        svc = AgentDiscoveryService(home=h)
        save_discovery_config(_disabled_config(), h)
        svc.set_manual_path('claude', 'cli', str(extless))
        svc.set_manual_path('qoder', 'cli', str(cjs))
        assert svc.get_config().manual_cli_paths['claude'] == str(extless)
        assert svc.get_config().manual_cli_paths['qoder'] == str(cjs)

    def test_cli_invocation_consistency_across_agents(self, tmp_path: Path):
        h = tmp_path
        import struct as _struct
        def _mk_valid_cli(name: str) -> Path:
            target = h / 'cli' / 'bin' / f'{name}.exe'
            target.parent.mkdir(parents=True, exist_ok=True)
            buf = bytearray(0x400)
            buf[0:2] = b'MZ'
            _struct.pack_into('<I', buf, 0x3C, 0x80)
            buf[0x80:0x84] = b'PE\x00\x00'
            _struct.pack_into('<HHIIIHH', buf, 0x84, 0x8664, 1, 0, 0, 0, 0xF0, 0x0002)
            _struct.pack_into('<H', buf, 0x98, 0x020B)
            target.write_bytes(bytes(buf))
            return _mk_cmd_shim(h / f'cli/{name}.cmd', f'@echo off\r\n"%~dp0\\bin\\{name}.exe" %*\r\n')
        claude_cli = _mk_valid_cli('claude')
        codex_cli = _mk_valid_cli('codex')
        gemini_cli = _mk_valid_cli('gemini')
        opencode_cli = _mk_valid_cli('opencode')
        prompt = h / 'prompt.txt'
        prompt.write_text('ping', encoding='utf-8')
        cfg_dir = h / 'cfg'
        cfg_dir.mkdir()

        cfg = _disabled_config(
            manual_cli_paths={
                'claude': str(claude_cli),
                'codex': str(codex_cli),
                'gemini': str(gemini_cli),
                'opencode': str(opencode_cli),
            }
        )
        save_discovery_config(cfg, h)
        svc = AgentDiscoveryService(home=h)
        res = discover_all(home=h, config=cfg, process_path='', use_cache=False, save_cache=False)

        with (
            patch.object(AR, '_UNIFIED_RESULT', res),
            patch.object(AR, 'get_discovery_service', return_value=svc),
            patch.object(AR, 'USER_HOME', h),
            patch.object(BC, 'USER_HOME', h),
        ):
            for agent_id, expected in [
                ('claude', str(claude_cli)),
                ('codex', str(codex_cli)),
                ('gemini', str(gemini_cli)),
                ('opencode', str(opencode_cli)),
            ]:
                inv = BC.resolve_agent_invocation(agent_id, 'cli', purpose='benchmark')
                assert inv.executable and Path(inv.executable).resolve() == Path(expected).resolve()
                assert inv.manual_override is True
                args, _env = BC.command_for(agent_id, cfg_dir, prompt, 'sess-1', True)
                assert any(Path(expected).resolve() == Path(part).resolve() for part in args if Path(part).exists())
                probe_exe = PR._resolve_cli_exe(agent_id)
                assert probe_exe and Path(probe_exe).resolve() == Path(expected).resolve()
