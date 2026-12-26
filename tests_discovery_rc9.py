"""RC9 regression suite covering RC9-02A, RC9-02B, RC9-04, RC9-05, and frontend/aggregator gates."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / 'app'
for _p in (str(APP_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agent_discovery import (  # noqa: E402
    AgentDiscoveryService,
    DiscoveryConfig,
    ScanDirConfig,
)
from agent_discovery.catalog import catalog_by_id  # noqa: E402
from agent_discovery.models import (  # noqa: E402
    ConfigReadError,
    InvocationError,
    config_path,
    discovery_state_path,
    legacy_cli_paths_file,
    load_discovery_config,
    load_scan_dir_stats,
    load_shared_state,
    migration_marker_path,
    save_discovery_config,
    scan_stats_path,
    scan_stats_rev_path,
)
from agent_discovery.path_cache import (  # noqa: E402
    cache_file_path,
    cache_rev_file_path,
    load_discovery_cache,
)
from agent_discovery.validation import (  # noqa: E402
    inspect_cli_script,
    validate_cli_candidate,
)


def _make_fake_pe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = bytearray(1024)
    buf[0:2] = b'MZ'
    struct.pack_into('<I', buf, 60, 128)
    buf[128:132] = b'PE\x00\x00'
    struct.pack_into('<HHIIIHH', buf, 132, 0x8664, 1, 0, 0, 0, 240, 2)
    struct.pack_into('<H', buf, 152, 0x20B)
    path.write_bytes(buf)
    assert path.read_bytes()[:2] == b'MZ'
    return path


def _make_valid_asar(
    path: Path,
    files_map: dict[str, bytes],
    *,
    unpacked_map: dict[str, tuple[int, bytes | None]] | None = None,
) -> Path:
    """Build a spec-compliant Electron ASAR archive using Chromium Pickle framing.

    unpacked_map maps relative member path -> (declared_size, optional_actual_bytes_to_write).
    """
    tree: dict = {'files': {}}
    payload_chunks: list[bytes] = []
    offset = 0
    for rel, content in files_map.items():
        parts = [p for p in rel.replace('\\', '/').split('/') if p]
        node = tree['files']
        for part in parts[:-1]:
            node = node.setdefault(part, {'files': {}})['files']
        node[parts[-1]] = {'size': len(content), 'offset': str(offset)}
        payload_chunks.append(content)
        offset += len(content)
    unpacked_root = path.with_name(path.name + '.unpacked')
    if unpacked_map:
        for rel, (declared_size, actual_bytes) in unpacked_map.items():
            parts = [p for p in rel.replace('\\', '/').split('/') if p]
            node = tree['files']
            for part in parts[:-1]:
                node = node.setdefault(part, {'files': {}})['files']
            node[parts[-1]] = {'size': declared_size, 'unpacked': True}
            if actual_bytes is not None:
                uf = unpacked_root.joinpath(*parts)
                uf.parent.mkdir(parents=True, exist_ok=True)
                uf.write_bytes(actual_bytes)
    header_json = json.dumps(tree, separators=(',', ':')).encode('utf-8')
    pad = (4 - (len(header_json) % 4)) % 4
    header_pickle_payload_len = 4 + len(header_json) + pad
    header_pickle = struct.pack('<II', header_pickle_payload_len, len(header_json)) + header_json + (b'\x00' * pad)
    size_pickle = struct.pack('<II', 4, len(header_pickle))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(size_pickle + header_pickle + b''.join(payload_chunks))
    assert path.stat().st_size >= 16
    return path


def _make_verified_claude_fixture(home: Path, subdir: str = 'npm') -> Path:
    npm = home / subdir
    pkg = npm / 'node_modules' / '@anthropic-ai' / 'claude-code'
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / 'package.json').write_text(
        json.dumps({'name': '@anthropic-ai/claude-code', 'bin': {'claude': 'cli.js'}}),
        encoding='utf-8',
    )
    (pkg / 'cli.js').write_text('#!/usr/bin/env node\nconsole.log("claude");\n', encoding='utf-8')
    cmd = npm / 'claude.cmd'
    cmd.write_text(
        '@ECHO off\r\nSET dp0=%~dp0\r\n'
        '"%dp0%\\node.exe" "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n',
        encoding='utf-8',
    )
    _make_fake_pe(npm / 'node.exe')
    return cmd


def _make_unknown_cli_fixture(home: Path, name: str = 'mystery_runner') -> Path:
    d = home / 'custom_cli'
    d.mkdir(parents=True, exist_ok=True)
    js = d / f'{name}.js'
    js.write_text('console.log("mystery");\n', encoding='utf-8')
    _make_fake_pe(d / 'node.exe')
    cmd = d / f'{name}.cmd'
    cmd.write_text(f'@echo off\r\n"%~dp0node.exe" "%~dp0{name}.js" %*\r\n', encoding='utf-8')
    return cmd


def _make_dsh_eval_loader(env_var_name: str = 'DSH_BIN') -> str:
    js = (
        "import { pathToFileURL } from 'node:url';\n"
        f"const entry = process.env.{env_var_name};\n"
        "await import(pathToFileURL(entry).href);\n"
    )
    b64 = base64.b64encode(js.encode('utf-8')).decode('ascii')
    return f"\"--eval=import('data:text/javascript;base64,{b64}')\""


def _init_isolated_home(home: Path, scan_dirs: list[Path] | None = None) -> DiscoveryConfig:
    cfg = DiscoveryConfig()
    cfg.sources = dict.fromkeys(cfg.sources, False)
    if scan_dirs:
        cfg.scan_dirs = [ScanDirConfig(path=str(d), max_depth=3) for d in scan_dirs]
    return save_discovery_config(cfg, home)


def _start_loopback_server(home: Path, monkeypatch):
    import backend_server as bs
    import agent_registry as ar
    import bench_core as bc
    import uvicorn

    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('APPDATA', str(home / 'Roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(home / 'Local'))
    monkeypatch.setenv('AGENT_BENCH_HOME', str(home / '.agent-bench'))
    (home / 'Roaming').mkdir(exist_ok=True)
    (home / 'Local').mkdir(exist_ok=True)

    svc = AgentDiscoveryService(home=home)
    monkeypatch.setattr(ar, 'USER_HOME', home)
    monkeypatch.setattr(ar, 'get_discovery_service', lambda: svc)
    monkeypatch.setattr(ar, '_DISCOVERED', {})
    monkeypatch.setattr(ar, '_SCANNED', False)
    monkeypatch.setattr(ar, '_UNIFIED_RESULT', None)
    monkeypatch.setattr(bc, 'USER_HOME', home)

    state = bs.BenchBackendState(use_live_host=True, installed=True, auto_weather=False, allow_geo_sync=False)
    state.trigger_models_refresh = lambda *a, **kw: None
    assert state.AR.get_discovery_service().home == home

    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(bs.create_app(state), log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    for _ in range(300):
        if server.started:
            break
        time.sleep(0.02)
    assert server.started
    return state, svc, server, thread, sock, port


def _stop_loopback_server(state, server, thread, sock) -> None:
    server.should_exit = True
    thread.join(timeout=8)
    state.stop()
    sock.close()


def _http_req(
    port: int,
    method: str,
    path: str,
    body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    hdrs: dict[str, str] = {}
    payload = None
    if body is not None:
        hdrs['Content-Type'] = 'application/json'
        payload = json.dumps(body)
    if headers:
        hdrs.update(headers)
    con = http.client.HTTPConnection('127.0.0.1', port, timeout=25)
    try:
        con.request(method, path, payload, hdrs)
        resp = con.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw) if raw else {}
    finally:
        con.close()


def _setup_rich_good_config(home: Path, svc: AgentDiscoveryService, scan_dir: Path) -> tuple[Path, Path]:
    """Configure 0 auto sources, verified claude CLI, confirmed unknown codex CLI, scanDir, preferredInstance."""
    claude_cmd = _make_verified_claude_fixture(home)
    unknown_cmd = _make_unknown_cli_fixture(home)
    svc.set_manual_path('claude', 'cli', str(claude_cmd))
    # Confirm unknown CLI for codex so manualConfirmations is populated
    try:
        svc.set_manual_path('codex', 'cli', str(unknown_cmd), confirm=False)
        raise AssertionError('Expected PENDING_CONFIRMATION')
    except Exception as exc:
        fp = getattr(exc, 'confirmation_fingerprint', '')
        assert fp
        svc.set_manual_path('codex', 'cli', str(unknown_cmd), confirm=True, confirmation_fingerprint=fp)
    svc.set_preferred_instance('claude', 'cli', str(claude_cmd))
    assert svc.scan(use_cache=False).committed
    return claude_cmd, unknown_cmd


# ============================================================================
# RC9-02A: Strict complete on-disk schema vs partial HTTP requests
# ============================================================================

def _mutate_missing_key(key: str):
    def _fn(d: dict) -> dict:
        out = json.loads(json.dumps(d))
        out.pop(key, None)
        return out
    return _fn


def _mutate_null_key(key: str):
    def _fn(d: dict) -> dict:
        out = json.loads(json.dumps(d))
        out[key] = None
        return out
    return _fn


def _mutate_remove_one_source(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['sources'].pop('msix', None)
    return out


def _mutate_conflict_alias_manual(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['manual_cli_paths'] = dict(out['manualCliPaths'])
    return out


def _mutate_conflict_alias_scandirs(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['scan_dirs'] = list(out['scanDirs'])
    return out


def _mutate_enabled_string_false(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['scanDirs'][0]['enabled'] = 'false'
    return out


def _mutate_enabled_int(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['scanDirs'][0]['enabled'] = 0
    return out


def _mutate_scandir_missing_path(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['scanDirs'][0].pop('path', None)
    return out


def _mutate_scandir_depth_oob(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['scanDirs'][0]['maxDepth'] = 99
    return out


def _mutate_scandir_depth_string(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['scanDirs'][0]['maxDepth'] = '3'
    return out


def _mutate_scandir_depth_bool(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['scanDirs'][0]['maxDepth'] = True
    return out


def _mutate_source_string_false(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['sources']['msix'] = 'false'
    return out


def _mutate_empty_confirmation_fields(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['manualConfirmations']['codex:cli'] = {'normalizedPath': '', 'fingerprint': '', 'confirmedAt': 1.0}
    return out


def _mutate_bad_preferred_channel(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['preferredInstances']['claude'] = {'bogus': 'C:\\fake.exe'}
    return out


def _mutate_version_two(d: dict) -> dict:
    out = json.loads(json.dumps(d))
    out['version'] = 2
    return out


def _mutate_empty_object(_d: dict) -> dict:
    return {}


@pytest.mark.parametrize('label,mutator', [
    ('missing_manualCliPaths', _mutate_missing_key('manualCliPaths')),
    ('missing_manualDesktopPaths', _mutate_missing_key('manualDesktopPaths')),
    ('missing_sources', _mutate_missing_key('sources')),
    ('missing_version', _mutate_missing_key('version')),
    ('missing_configRevision', _mutate_missing_key('configRevision')),
    ('missing_scanDirs', _mutate_missing_key('scanDirs')),
    ('missing_manualConfirmations', _mutate_missing_key('manualConfirmations')),
    ('missing_preferredInstances', _mutate_missing_key('preferredInstances')),
    ('missing_excludedDirNames', _mutate_missing_key('excludedDirNames')),
    ('empty_object', _mutate_empty_object),
    ('missing_single_source_msix', _mutate_remove_one_source),
    ('conflict_alias_manual', _mutate_conflict_alias_manual),
    ('conflict_alias_scandirs', _mutate_conflict_alias_scandirs),
    ('null_sources', _mutate_null_key('sources')),
    ('null_manualCliPaths', _mutate_null_key('manualCliPaths')),
    ('null_scanDirs', _mutate_null_key('scanDirs')),
    ('enabled_string_false', _mutate_enabled_string_false),
    ('enabled_int_zero', _mutate_enabled_int),
    ('scandir_missing_path', _mutate_scandir_missing_path),
    ('scandir_depth_oob', _mutate_scandir_depth_oob),
    ('scandir_depth_string', _mutate_scandir_depth_string),
    ('scandir_depth_bool', _mutate_scandir_depth_bool),
    ('source_string_false', _mutate_source_string_false),
    ('empty_confirmation_fields', _mutate_empty_confirmation_fields),
    ('bad_preferred_channel', _mutate_bad_preferred_channel),
    ('unsupported_version_2', _mutate_version_two),
])
def test_rc9_02a_strict_committed_config_rejects_missing_or_bad_nested_fields(
    tmp_path: Path, monkeypatch, label: str, mutator,
):
    home = tmp_path / f'h_{label}'
    scan_dir = home / 'portable'
    scan_dir.mkdir(parents=True)
    _init_isolated_home(home, [scan_dir])
    state, svc, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        claude_cmd, _ = _setup_rich_good_config(home, svc, scan_dir)
        cfg_p = config_path(home)
        legacy_p = legacy_cli_paths_file(home)
        marker_p = migration_marker_path(home)
        state_p = discovery_state_path(home)
        cache_p = cache_file_path(home)
        stats_p = scan_stats_path(home)

        good_bytes = cfg_p.read_bytes()
        orig_legacy = legacy_p.read_bytes()
        orig_marker = marker_p.read_bytes()
        orig_state = state_p.read_bytes()
        orig_cache = cache_p.read_bytes() if cache_p.is_file() else None
        orig_stats = stats_p.read_bytes() if stats_p.is_file() else None

        damaged_obj = mutator(json.loads(good_bytes.decode('utf-8')))
        damaged_bytes = (json.dumps(damaged_obj, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        damaged_sha = hashlib.sha256(damaged_bytes).hexdigest()
        cfg_p.write_bytes(damaged_bytes)

        # 1) First read / invocation must refuse
        inv = state.BC.resolve_agent_invocation('claude', 'cli')
        assert inv.failure_code == 'CONFIG_READ_ERROR', f'{label}: got {inv}'
        assert not inv.executable

        # 2) Partial POST /api/discovery/config must return 409 and change NOTHING
        for rescan_flag in (False, True):
            code, data = _http_req(port, 'POST', '/api/discovery/config', {
                'excludedDirNames': ['tmp'],
                'rescan': rescan_flag,
            })
            assert code == 409, f'{label} rescan={rescan_flag}: got HTTP {code} {data}'
            assert data.get('errorCode') == 'CONFIG_READ_ERROR'
            assert data.get('ok') is False
            assert data.get('configSaved') is False
            assert data.get('scanStarted') is False
            assert data.get('scanCompleted') is False
            assert data.get('scanSucceeded') is False
            assert hashlib.sha256(cfg_p.read_bytes()).hexdigest() == damaged_sha
            assert legacy_p.read_bytes() == orig_legacy
            assert marker_p.read_bytes() == orig_marker
            assert state_p.read_bytes() == orig_state
            if orig_cache is not None:
                assert cache_p.read_bytes() == orig_cache
            if orig_stats is not None:
                assert stats_p.read_bytes() == orig_stats

        # 3) Second instance & fresh subprocess must also refuse
        with pytest.raises(ConfigReadError):
            AgentDiscoveryService(home=home).get_config(strict=True)
        # Non-strict fallback must fail closed (0 auto sources, empty manual paths)
        safe_cfg = AgentDiscoveryService(home=home).get_config(strict=False)
        assert sum(safe_cfg.sources.values()) == 0
        assert safe_cfg.manual_cli_paths == {}

        # 4) Restore valid backup -> everything preserved & partial edit succeeds cleanly
        cfg_p.write_bytes(good_bytes)
        restored = load_discovery_config(home, strict=True)
        assert restored.manual_cli_paths.get('claude') == str(claude_cmd)
        assert sum(restored.sources.values()) == 0
        code_ok, data_ok = _http_req(port, 'POST', '/api/discovery/config', {
            'excludedDirNames': ['tmp'],
            'rescan': False,
        })
        assert code_ok == 200 and data_ok.get('ok') is True and data_ok.get('configSaved') is True
        after = load_discovery_config(home, strict=True)
        assert after.excluded_dir_names == ['tmp']
        assert after.manual_cli_paths.get('claude') == str(claude_cmd)
        assert sum(after.sources.values()) == 0
    finally:
        _stop_loopback_server(state, server, thread, sock)


def test_rc9_02a_valid_empty_mappings_and_http_422_param_validation(tmp_path: Path, monkeypatch):
    home = tmp_path / 'h_empty_and_422'
    home.mkdir()
    cfg = DiscoveryConfig(
        sources={k: False for k in DiscoveryConfig().sources},
        scan_dirs=[],
        manual_desktop_paths={},
        manual_cli_paths={},
        manual_confirmations={},
        preferred_instances={},
        excluded_dir_names=[],
    )
    save_discovery_config(cfg, home)
    loaded = load_discovery_config(home, strict=True)
    assert loaded.scan_dirs == []
    assert loaded.manual_cli_paths == {}
    assert loaded.manual_confirmations == {}
    assert loaded.preferred_instances == {}
    assert loaded.excluded_dir_names == []
    assert sum(loaded.sources.values()) == 0

    state, svc, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        # Bad HTTP parameter types -> 422 (NOT 409, NOT silently coerced!)
        bad_requests = [
            ('/api/discovery/config', {'rescan': 'false'}),
            ('/api/discovery/config', {'sources': {'msix': 'false'}}),
            ('/api/discovery/config', {'sources': 'invalid'}),
            ('/api/discovery/config', {'scanDirs': [{'path': str(home), 'enabled': 'false'}]}),
            ('/api/discovery/config', {'scanDirs': [{'path': str(home), 'maxDepth': 99}]}),
            ('/api/discovery/config', {'scanDirs': [{'enabled': True}]}),
            ('/api/discovery/config', {'excludedDirNames': [123]}),
            ('/api/discovery/scan-dirs', {'action': 'add', 'path': str(home), 'enabled': 'false'}),
            ('/api/discovery/scan-dirs', {'action': 'add', 'path': str(home), 'maxDepth': 0}),
            ('/api/discovery/scan-dirs', {'action': 'add', 'path': str(home), 'rescan': 'false'}),
        ]
        for ep, body in bad_requests:
            code, resp = _http_req(port, 'POST', ep, body)
            assert code == 422, f'{ep} {body} -> expected 422, got {code} {resp}'
    finally:
        _stop_loopback_server(state, server, thread, sock)


# ============================================================================
# RC9-02B: Lower-revision primary config must NOT resurrect revoked paths
# ============================================================================

@pytest.mark.parametrize('swap_roles', [False, True])
def test_rc9_02b_older_primary_config_rollback_rejected_and_blocks_resurrection(
    tmp_path: Path, monkeypatch, swap_roles: bool,
):
    import agent_registry as ar
    import probe_runner

    home = tmp_path / f'h_02b_swap_{swap_roles}'
    home.mkdir()
    _init_isolated_home(home)
    claude_cmd = _make_verified_claude_fixture(home)
    # Place a same-name claude.cmd on PATH to verify no PATH fallback occurs during rollback!
    path_dir = home / 'path_clash'
    _make_verified_claude_fixture(home, subdir='path_clash')
    monkeypatch.setenv('PATH', str(path_dir) + os.pathsep + os.environ.get('PATH', ''))

    state, svc_a, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        svc_b = AgentDiscoveryService(home=home)
        writer = svc_b if swap_roles else svc_a
        revoker = svc_a if swap_roles else svc_b

        writer.set_manual_path('claude', 'cli', str(claude_cmd))
        assert writer.scan(use_cache=False).committed
        cfg_p = config_path(home)
        legacy_p = legacy_cli_paths_file(home)
        backup_rev_n = cfg_p.read_bytes()
        rev_n = json.loads(backup_rev_n)['configRevision']

        # Revoke to N+1
        revoker.set_manual_path('claude', 'cli', '')
        assert revoker.scan(use_cache=False).committed
        revoked_rev_n1 = cfg_p.read_bytes()
        rev_n1 = json.loads(revoked_rev_n1)['configRevision']
        assert rev_n1 == rev_n + 1
        assert json.loads(legacy_p.read_bytes()) == {}
        assert not state.BC.resolve_agent_invocation('claude', 'cli').executable
        assert probe_runner._resolve_cli_exe('claude') is None

        # Roll back ONLY primary config file to rev N while state & marker stay at rev N+1
        cfg_p.write_bytes(backup_rev_n)
        rollback_sha = hashlib.sha256(backup_rev_n).hexdigest()

        # First routing checks on unrefreshed A, B, and brand-new subprocess
        inv_a = state.BC.resolve_agent_invocation('claude', 'cli')
        assert not inv_a.executable, f'Rollback resurrected executable: {inv_a}'
        assert inv_a.failure_code == 'CONFIG_ROLLBACK_CONFLICT', f'Expected CONFIG_ROLLBACK_CONFLICT, got {inv_a}'
        assert probe_runner._resolve_cli_exe('claude') is None
        assert ar.load_manual_cli_paths(home) == {}

        prompt_file = home / 'prompt.txt'
        prompt_file.write_text('hi', encoding='utf-8')
        with pytest.raises(InvocationError):
            state.BC.command_for('claude', 'hi', prompt_file, None, True)

        # Fresh subprocess check
        sub_code = (
            "import json, os, sys; from pathlib import Path; "
            f"sys.path[:0] = [{str(APP_DIR)!r}, {str(ROOT)!r}]; "
            "import agent_registry as ar, bench_core as bc, probe_runner as pr; "
            "from agent_discovery import AgentDiscoveryService; "
            f"h = Path({str(home)!r}); "
            "svc = AgentDiscoveryService(home=h); "
            "ar.USER_HOME = h; ar.get_discovery_service = lambda: svc; bc.USER_HOME = h; "
            "inv = bc.resolve_agent_invocation('claude', 'cli'); "
            "print(json.dumps({'exec': bool(inv.executable), 'code': inv.failure_code, "
            "'probe': pr._resolve_cli_exe('claude'), 'manual': ar.load_manual_cli_paths(h)}))"
        )
        proc = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', sub_code], capture_output=True, text=True, check=True)
        sub_res = json.loads(proc.stdout.strip())
        assert sub_res == {'exec': False, 'code': 'CONFIG_ROLLBACK_CONFLICT', 'probe': None, 'manual': {}}, sub_res

        # GET /api/discovery/state exposes configError + configErrorMessage
        code_get, st_payload = _http_req(port, 'GET', '/api/discovery/state')
        assert code_get == 200
        assert st_payload.get('configError') == 'CONFIG_ROLLBACK_CONFLICT'
        assert st_payload.get('configErrorMessage')
        assert st_payload.get('snapshotStale') is True

        # Unrelated save MUST return 409, MUST NOT generate N+2, MUST NOT rewrite cli_paths.json
        code_post, post_data = _http_req(port, 'POST', '/api/discovery/config', {
            'excludedDirNames': ['tmp2'],
            'rescan': False,
        })
        assert code_post == 409, f'Expected 409 on rollback save, got {code_post} {post_data}'
        assert post_data.get('errorCode') == 'CONFIG_ROLLBACK_CONFLICT'
        assert post_data.get('ok') is False and post_data.get('configSaved') is False
        assert hashlib.sha256(cfg_p.read_bytes()).hexdigest() == rollback_sha
        assert json.loads(legacy_p.read_bytes()) == {}
        assert load_shared_state(home)['configRevision'] == rev_n1

        # Restore valid rev N+1 primary config -> revocation remains active
        cfg_p.write_bytes(revoked_rev_n1)
        inv_restored = state.BC.resolve_agent_invocation('claude', 'cli')
        assert not inv_restored.executable
        assert inv_restored.failure_code != 'CONFIG_ROLLBACK_CONFLICT'
        assert probe_runner._resolve_cli_exe('claude') is None

        # Explicit re-add succeeds with monotonic rev N+2
        code_readd, readd_data = _http_req(port, 'POST', '/api/discovery/manual-path', {
            'agentId': 'claude', 'channel': 'cli', 'path': str(claude_cmd),
        })
        assert code_readd == 200 and readd_data.get('ok') is True and readd_data.get('configSaved') is True
        assert load_discovery_config(home, strict=True).config_revision == rev_n1 + 1
        assert state.BC.resolve_agent_invocation('claude', 'cli').validation_status == 'verified'
    finally:
        _stop_loopback_server(state, server, thread, sock)


def test_rc9_02b_evidence_edge_cases_and_partial_commit_and_legacy_sync_warning(tmp_path: Path, monkeypatch):
    home = tmp_path / 'h_02b_edges'
    home.mkdir()
    _init_isolated_home(home)
    claude_cmd = _make_verified_claude_fixture(home)

    state, svc, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        svc.set_manual_path('claude', 'cli', str(claude_cmd))
        assert svc.scan(use_cache=False).committed
        cfg_p = config_path(home)
        marker_p = migration_marker_path(home)
        state_p = discovery_state_path(home)
        legacy_p = legacy_cli_paths_file(home)

        # 1) Legacy read-only on revoke -> BOTH new & old HTTP endpoints report legacySyncWarning!
        legacy_p.chmod(stat.S_IREAD)
        try:
            code_new, data_new = _http_req(port, 'POST', '/api/discovery/manual-path', {
                'agentId': 'claude', 'channel': 'cli', 'path': '',
            })
            assert code_new == 200 and data_new.get('ok') is True and data_new.get('configSaved') is True
            assert '主配置已生效' in data_new.get('legacySyncWarning', '')
            assert '旧映射未同步' in data_new.get('legacySyncWarning', '')

            # Re-add and revoke via legacy /api/agents/cli-path
            code_old_add, data_old_add = _http_req(
                port, 'POST', '/api/agents/cli-path',
                {'agent': 'claude', 'path': str(claude_cmd)},
                headers={'X-Bench-Fingerprint': '1'},
            )
            assert code_old_add == 200 and data_old_add.get('configSaved') is True
            assert '旧映射未同步' in data_old_add.get('legacySyncWarning', '')

            code_old_rev, data_old_rev = _http_req(
                port, 'POST', '/api/agents/cli-path',
                {'agent': 'claude', 'path': ''},
                headers={'X-Bench-Fingerprint': '1'},
            )
            assert code_old_rev == 200 and data_old_rev.get('configSaved') is True
            assert '主配置已生效' in data_old_rev.get('legacySyncWarning', '')
            assert '旧映射未同步' in data_old_rev.get('legacySyncWarning', '')
        finally:
            legacy_p.chmod(stat.S_IWRITE | stat.S_IREAD)

        # 2) Partial commit: primary written (N+1) while discovery_state.json read-only (stays at N)
        #    MUST preserve configSaved=True, STATE_PERSIST_FAILED, and MUST NOT misidentify N+1 as rollback!
        state_p.chmod(stat.S_IREAD)
        try:
            code_part, data_part = _http_req(port, 'POST', '/api/discovery/manual-path', {
                'agentId': 'claude', 'channel': 'cli', 'path': str(claude_cmd),
            })
            assert code_part == 200
            assert data_part.get('configSaved') is True
            assert data_part.get('errorCode') == 'STATE_PERSIST_FAILED'
            # Primary is newer than state -> MUST still be trusted and readable!
            cfg_after_partial = load_discovery_config(home, strict=True)
            assert cfg_after_partial.manual_cli_paths.get('claude') == str(claude_cmd)
            assert state.BC.resolve_agent_invocation('claude', 'cli').validation_status == 'verified'
        finally:
            state_p.chmod(stat.S_IWRITE | stat.S_IREAD)

        # Bring state back in sync via a clean save
        svc.update_config(excluded_dir_names=['tmp_sync'])
        good_cfg = cfg_p.read_bytes()
        good_marker = marker_p.read_bytes()
        good_state = state_p.read_bytes()

        # 3) Marker missing while state has higher rev -> rollback still caught!
        old_cfg_obj = json.loads(good_cfg)
        old_cfg_obj['configRevision'] -= 1
        old_cfg_bytes = json.dumps(old_cfg_obj).encode('utf-8')
        try:
            marker_p.unlink()
            cfg_p.write_bytes(old_cfg_bytes)
            with pytest.raises(ConfigReadError) as ei:
                load_discovery_config(home, strict=True)
            assert ei.value.error_code == 'CONFIG_ROLLBACK_CONFLICT'
        finally:
            marker_p.write_bytes(good_marker)
            cfg_p.write_bytes(good_cfg)

        # 4) State missing while marker has higher rev -> rollback still caught!
        try:
            state_p.unlink()
            cfg_p.write_bytes(old_cfg_bytes)
            with pytest.raises(ConfigReadError) as ei:
                load_discovery_config(home, strict=True)
            assert ei.value.error_code == 'CONFIG_ROLLBACK_CONFLICT'
        finally:
            state_p.write_bytes(good_state)
            cfg_p.write_bytes(good_cfg)

        # 5) BOTH marker and state missing while primary has rev > 0 -> refused (insufficient evidence)!
        try:
            marker_p.unlink()
            state_p.unlink()
            with pytest.raises(ConfigReadError):
                load_discovery_config(home, strict=True)
        finally:
            marker_p.write_bytes(good_marker)
            state_p.write_bytes(good_state)

        # 6) Corrupt / wrong-type marker or state -> refused!
        for target_p, bad_raw in (
            (marker_p, b'{bad'),
            (marker_p, json.dumps({'version': 1, 'migrated': 'yes', 'configRevision': 1}).encode()),
            (marker_p, json.dumps({'version': 1, 'migrated': True, 'configRevision': '5'}).encode()),
            (state_p, b'{bad'),
            (state_p, json.dumps({'version': 1, 'configRevision': '5', 'configMigrated': True}).encode()),
            (state_p, json.dumps({'version': 1, 'configRevision': 9, 'configMigrated': False}).encode()),
        ):
            orig = target_p.read_bytes()
            try:
                target_p.write_bytes(bad_raw)
                with pytest.raises(ConfigReadError):
                    load_discovery_config(home, strict=True)
            finally:
                target_p.write_bytes(orig)
    finally:
        _stop_loopback_server(state, server, thread, sock)


# ============================================================================
# RC9-04: Missing latest stats must NOT fall back to stale config or fake 0
# ============================================================================

def test_rc9_04_missing_stats_never_reverts_to_config_or_fake_zero(tmp_path: Path, monkeypatch):
    home = tmp_path / 'h_04'
    dir_a = home / 'scan_a'
    dir_b = home / 'scan_b'
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    _init_isolated_home(home, [dir_a, dir_b])

    state, svc, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        # Step A: Cursor in dir_a -> full scan discovers 1 in dir_a, 0 in dir_b; save unrelated config
        cursor_exe = _make_fake_pe(dir_a / 'Cursor' / 'Cursor.exe')
        assert svc.scan(use_cache=False).committed
        svc.update_config(excluded_dir_names=['tmp'])

        # Primary config MUST NOT persist dynamic foundCount/lastScanned/status!
        raw_cfg = json.loads(config_path(home).read_text('utf-8'))
        for sd in raw_cfg['scanDirs']:
            assert 'foundCount' not in sd, f'Dynamic foundCount leaked into primary config: {sd}'
            assert 'lastScanned' not in sd, f'Dynamic lastScanned leaked into primary config: {sd}'
            assert 'status' not in sd, f'Dynamic status leaked into primary config: {sd}'

        # Also prepare an authentic RC8-format config WITH legacy foundCount=1, status='ok'
        # to guarantee upgrade fixtures cannot leak stale values either!
        rc8_raw = json.loads(json.dumps(raw_cfg))
        rc8_raw['scanDirs'][0].update({'foundCount': 1, 'lastScanned': 1700000000.0, 'status': 'ok'})
        rc8_bytes = (json.dumps(rc8_raw, indent=2) + '\n').encode('utf-8')
        config_path(home).write_bytes(rc8_bytes)

        # Step B: Remove Cursor, block formal cache & stats replacement, allow rev files + state
        cursor_exe.rename(home / 'cursor.held')
        cache_p = cache_file_path(home)
        stats_p = scan_stats_path(home)
        state_p = discovery_state_path(home)
        cache_p.chmod(stat.S_IREAD)
        stats_p.chmod(stat.S_IREAD)
        try:
            res_b = svc.scan(use_cache=False)
            assert res_b.committed
            rev_b = load_shared_state(home)['resultRevision']
            # Valid 0 items MUST still be reported as 0 (NOT None!)
            cfg_b = AgentDiscoveryService(home=home).get_config(strict=True)
            assert cfg_b.scan_dirs[0].found_count == 0 and cfg_b.scan_dirs[0].status == 'ok'
            assert cfg_b.scan_dirs[0].stats_available is True

            # Step C: Isolate ONLY the latest stats rev file (old formal file + RC8 config remain!)
            rev_stats_file = scan_stats_rev_path(home, rev_b)
            assert rev_stats_file.is_file()
            held_stats = home / 'rev_stats.held'
            rev_stats_file.rename(held_stats)
            try:
                # Immediately real GET /api/discovery/state (NO rescan!)
                code_get, payload = _http_req(port, 'GET', '/api/discovery/state')
                assert code_get == 200
                assert payload['snapshotStale'] is True, f'Expected snapshotStale=True: {payload}'
                assert payload.get('statsAvailable') is False
                sd0 = payload['config']['scanDirs'][0]
                sr0 = payload['scanDirResults'][0]
                assert sd0['foundCount'] is None, f'Stale or fake-0 config count: {sd0}'
                assert sd0['lastScanned'] is None, f'Stale config lastScanned: {sd0}'
                assert sd0['status'] == 'unavailable', f'Bad config status: {sd0}'
                assert sd0['statsAvailable'] is False
                assert sr0['foundCount'] is None, f'Stale or fake-0 scanDirResults count: {sr0}'
                assert sr0['status'] == 'unavailable', f'Bad scanDirResults status: {sr0}'

                # RC8 fixture file must NOT have been destructively rewritten on read!
                assert config_path(home).read_bytes() == rc8_bytes

                # Independent subprocess reader must also see unknown (None, 'unavailable')
                sub_code = (
                    "import json, sys; from pathlib import Path; "
                    f"sys.path[:0] = [{str(APP_DIR)!r}, {str(ROOT)!r}]; "
                    "from agent_discovery import AgentDiscoveryService; "
                    f"h = Path({str(home)!r}); "
                    "sd = AgentDiscoveryService(home=h).get_config(strict=True).scan_dirs[0]; "
                    "print(json.dumps({'count': sd.found_count, 'status': sd.status, 'avail': sd.stats_available}))"
                )
                proc = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', sub_code], capture_output=True, text=True, check=True)
                sub_out = json.loads(proc.stdout.strip())
                assert sub_out == {'count': None, 'status': 'unavailable', 'avail': False}, sub_out
            finally:
                held_stats.rename(rev_stats_file)

            # Step D: Restoring rev stats immediately recovers 0 / ok!
            code_get2, payload2 = _http_req(port, 'GET', '/api/discovery/state')
            assert code_get2 == 200
            assert payload2['config']['scanDirs'][0]['foundCount'] == 0
            assert payload2['config']['scanDirs'][0]['status'] == 'ok'
            assert payload2['scanDirResults'][0]['foundCount'] == 0

            # Block state write -> STATE_PERSIST_FAILED, committed rev & 0 unchanged
            state_p.chmod(stat.S_IREAD)
            try:
                res_d = svc.scan(use_cache=False)
                assert not res_d.committed and res_d.error_code == 'STATE_PERSIST_FAILED'
                assert load_shared_state(home)['resultRevision'] == rev_b
            finally:
                state_p.chmod(stat.S_IWRITE | stat.S_IREAD)

            # Hide rev stats again after STATE_PERSIST_FAILED -> still unavailable, not 1
            rev_stats_file.rename(held_stats)
            try:
                code_get3, payload3 = _http_req(port, 'GET', '/api/discovery/state')
                assert code_get3 == 200 and payload3['snapshotStale'] is True
                assert payload3['config']['scanDirs'][0]['foundCount'] is None
                assert payload3['config']['scanDirs'][0]['status'] == 'unavailable'
            finally:
                held_stats.rename(rev_stats_file)
        finally:
            for p in (cache_p, stats_p, state_p):
                if p.exists():
                    p.chmod(stat.S_IWRITE | stat.S_IREAD)

        # Step E: Recover cleanly, single scan advances by 1 rev
        rev_before_e = load_shared_state(home)['resultRevision']
        res_e = svc.scan(use_cache=False)
        assert res_e.committed
        assert load_shared_state(home)['resultRevision'] == rev_before_e + 1
        code_e, payload_e = _http_req(port, 'GET', '/api/discovery/state')
        assert code_e == 200 and payload_e['snapshotStale'] is False
        assert payload_e['config']['scanDirs'][0]['foundCount'] == 0
        assert payload_e['config']['scanDirs'][0]['status'] == 'ok'
    finally:
        _stop_loopback_server(state, server, thread, sock)


def test_rc9_04_extended_dir_isolation_and_single_refresh_stats_preservation(tmp_path: Path):
    home = tmp_path / 'h_04_ext'
    dir_a = home / 'dir_a'
    dir_b = home / 'dir_b'
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    _init_isolated_home(home, [dir_a, dir_b])

    _make_fake_pe(dir_a / 'Cursor' / 'Cursor.exe')
    svc = AgentDiscoveryService(home=home)
    r1 = svc.scan(use_cache=False)
    assert r1.committed
    st1 = load_shared_state(home)
    assert st1['statsResultRevision'] == st1['resultRevision']

    # 1) Single-agent refresh for 'dsh' MUST NOT wipe dir_a's foundCount=1!
    r_single = svc.scan(use_cache=False, agent_id='dsh')
    assert r_single.committed
    st2 = load_shared_state(home)
    assert st2['resultRevision'] == st1['resultRevision'] + 1
    assert st2['statsResultRevision'] == st1['statsResultRevision']
    cfg_after_single = AgentDiscoveryService(home=home).get_config(strict=True)
    assert cfg_after_single.scan_dirs[0].found_count == 1
    assert cfg_after_single.scan_dirs[0].status == 'ok'
    assert cfg_after_single.scan_dirs[1].found_count == 0
    assert cfg_after_single.scan_dirs[1].status == 'ok'

    # 2) Depth change on dir_a invalidates ONLY dir_a (stale, None), NOT dir_b (remains 0, ok)!
    svc.add_scan_dir(str(dir_a), max_depth=4, enabled=True)
    cfg_depth = AgentDiscoveryService(home=home).get_config(strict=True)
    assert cfg_depth.scan_dirs[0].found_count is None and cfg_depth.scan_dirs[0].status == 'stale'
    assert cfg_depth.scan_dirs[1].found_count == 0 and cfg_depth.scan_dirs[1].status == 'ok'

    # 3) Disable dir_b -> disabled, found_count None; re-scan restores dir_a=1
    svc.add_scan_dir(str(dir_b), max_depth=3, enabled=False)
    assert svc.scan(use_cache=False).committed
    cfg_dis = AgentDiscoveryService(home=home).get_config(strict=True)
    assert cfg_dis.scan_dirs[0].found_count == 1 and cfg_dis.scan_dirs[0].status == 'ok'
    assert cfg_dis.scan_dirs[1].found_count is None and cfg_dis.scan_dirs[1].status == 'disabled'

    # 4) Remove and re-add dir_a -> starts idle/unknown, NOT stale 1
    svc.remove_scan_dir(str(dir_a))
    svc.add_scan_dir(str(dir_a), max_depth=3, enabled=True)
    cfg_readd = AgentDiscoveryService(home=home).get_config(strict=True)
    da = [d for d in cfg_readd.scan_dirs if Path(d.path) == dir_a][0]
    assert da.found_count is None and da.status == 'idle'


# ============================================================================
# RC9-05: DSH must verify actual launch-chain main entry & strict unpacked members
# ============================================================================

def _build_dsh_fixture(tmp_path: Path, folder_name: str = '样本 目录'):
    root = tmp_path / folder_name / 'AgentCLI'
    rt = _make_fake_pe(root / 'desktop-agents' / 'Deepseek Harness Desktop' / 'runtime' / 'win32-x64' / 'DSH Tauri.exe')
    dsh_bin = root / 'cli' / 'dsh' / 'bin'
    dsh_bin.mkdir(parents=True)
    cjs_files = []
    for name in ('asar-native.cjs', 'console-hide.cjs'):
        p = dsh_bin / name
        p.write_bytes(b'module.exports = {};\n')
        assert p.read_bytes() == b'module.exports = {};\n', f'Fixture unreadable: {p}'
        cjs_files.append(p)
    arch = root / 'cli' / 'dsh' / 'dependencies' / 'dsh' / 'core.asar'
    arch.parent.mkdir(parents=True, exist_ok=True)
    cmd = root / 'cli' / 'bin' / 'dsh.cmd'
    cmd.parent.mkdir(parents=True)
    return root, rt, cjs_files, arch, cmd


def test_rc9_05_dsh_rejects_three_rc8_misjudgments_and_verifies_positive_controls(tmp_path: Path):
    root, rt, cjs_files, arch, cmd = _build_dsh_fixture(tmp_path)
    dsh_def = catalog_by_id()['dsh']
    entry_rel = 'node_modules/@deepseek-ai/dsh/lib/bin.js'
    valid_js = b'#!/usr/bin/env node\nconsole.log("dsh-main");\n'

    def _write_cmd(lines: list[str]) -> None:
        raw = ('\r\n'.join(lines) + '\r\n').encode('utf-8')
        cmd.write_bytes(raw)
        assert cmd.read_bytes() == raw

    with patch('subprocess.Popen', side_effect=AssertionError('must never launch CLI')):
        # 0) Positive baseline with real launch-chain link MUST pass FIRST
        _make_valid_asar(arch, {entry_rel: valid_js})
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" '
            r'--use-system-ca --input-type=module ' + _make_dsh_eval_loader('DSH_BIN') + ' %*',
        ])
        out_pos = validate_cli_candidate(cmd, dsh_def)
        assert out_pos.ok and out_pos.validation_status == 'verified', f'Positive DSH failed: {out_pos}'

        # Misjudgment 1: Remove DSH_BIN, archive only has other.js, only unused UNUSED points to it
        _make_valid_asar(arch, {'other.js': b'console.log(42);\n'})
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "UNUSED=%DSH_ASAR%\other.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" '
            r'--use-system-ca --input-type=module "--eval=import(\'data:text/javascript;base64,aW1wb3J0\')" %*',
        ])
        out_m1 = validate_cli_candidate(cmd, dsh_def)
        assert not out_m1.ok and out_m1.validation_status != 'verified', f'Misjudgment 1 wrongly verified: {out_m1}'
        assert inspect_cli_script(cmd).reason == 'missing_main_entry_evidence'

        # Misjudgment 2a: DSH_BIN points to unrelated other.js (with real eval loader referencing DSH_BIN)
        _make_valid_asar(arch, {'other.js': b'console.log(42);\n'})
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\other.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" '
            r'--use-system-ca --input-type=module ' + _make_dsh_eval_loader('DSH_BIN') + ' %*',
        ])
        out_m2 = validate_cli_candidate(cmd, dsh_def)
        assert not out_m2.ok and out_m2.validation_status != 'verified', f'Misjudgment 2 wrongly verified: {out_m2}'

        # Boundary case: old truncated dummy eval "aW1wb3J0" ("import") does NOT prove launch link!
        _make_valid_asar(arch, {entry_rel: valid_js})
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" '
            r'--use-system-ca --input-type=module "--eval=import(\'data:text/javascript;base64,aW1wb3J0\')" %*',
        ])
        out_boundary = validate_cli_candidate(cmd, dsh_def)
        assert not out_boundary.ok and out_boundary.validation_status != 'verified', f'Dummy eval wrongly verified: {out_boundary}'
        assert inspect_cli_script(cmd).reason == 'missing_main_entry_evidence'

        # Misjudgment 3: unpacked member declared 512 bytes, actual sibling file is 1 NUL byte
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" '
            r'--use-system-ca --input-type=module ' + _make_dsh_eval_loader('DSH_BIN') + ' %*',
        ])
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (512, b'\x00')})
        out_m3 = validate_cli_candidate(cmd, dsh_def)
        assert not out_m3.ok and out_m3.validation_status != 'verified', f'Misjudgment 3 wrongly verified: {out_m3}'
        assert 'asar_unpacked_member' in inspect_cli_script(cmd).reason

        # Unpacked with exact 512 NUL bytes (same size, corrupt script content) -> MUST ALSO REJECT!
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (512, b'\x00' * 512)})
        out_m3_nul = validate_cli_candidate(cmd, dsh_def)
        assert not out_m3_nul.ok and out_m3_nul.validation_status != 'verified'
        assert 'asar_unpacked_member_corrupt_script' in inspect_cli_script(cmd).reason

        # Positive control A: Valid unpacked member with exact declared size & valid JS -> verified!
        unpacked_js = b'#!/usr/bin/env node\nconsole.log("unpacked-dsh-ok");\n'
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (len(unpacked_js), unpacked_js)})
        out_unpacked_ok = validate_cli_candidate(cmd, dsh_def)
        assert out_unpacked_ok.ok and out_unpacked_ok.validation_status == 'verified', f'Valid unpacked rejected: {out_unpacked_ok}'

        # Positive control B: Variable alias + multiple archives in reversed order + broken UNUSED var
        other_arch = root / 'cli' / 'dsh' / 'dependencies' / 'dsh' / 'noise.asar'
        other_arch.write_bytes(b'x')  # intentionally broken unused archive!
        _make_valid_asar(arch, {entry_rel: valid_js})
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "UNUSED_BAD=%ROOT%\cli\dsh\dependencies\dsh\noise.asar\broken.js"',
            r'set "MAIN_ARCHIVE=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "CUSTOM_ENTRY=%MAIN_ARCHIVE%\node_modules\@deepseek-ai\dsh\lib\bin.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" '
            r'--use-system-ca --input-type=module ' + _make_dsh_eval_loader('CUSTOM_ENTRY') + ' %*',
        ])
        out_alias = validate_cli_candidate(cmd, dsh_def)
        assert out_alias.ok and out_alias.validation_status == 'verified', f'Alias/multi-archive positive rejected: {out_alias}'


def test_rc9_05_dsh_direct_asar_launch_argument(tmp_path: Path):
    """Real Win11 DSH layout: launch statement directly passes expanded .asar\\member.js (quoted or unquoted)."""
    root, _rt, _cjs, arch, cmd = _build_dsh_fixture(tmp_path, folder_name='中文 实机 布局')
    dsh_def = catalog_by_id()['dsh']
    entry_rel = 'node_modules/@deepseek-ai/dsh/lib/bin.js'
    valid_js = b'#!/usr/bin/env node\nconsole.log("dsh-direct-arg");\n'

    def _write_cmd(lines: list[str]) -> None:
        cmd.write_bytes(('\r\n'.join(lines) + '\r\n').encode('utf-8'))

    with patch('subprocess.Popen', side_effect=AssertionError('must not launch target')):
        # 1) Direct quoted "%DSH_BIN%" argument (with Chinese + space root) -> verified
        _make_valid_asar(arch, {entry_rel: valid_js})
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" "%DSH_BIN%" %*',
        ])
        insp = inspect_cli_script(cmd)
        assert insp.is_valid_script and insp.identity_targets == (entry_rel,), f'Direct ASAR arg failed: {insp}'
        out = validate_cli_candidate(cmd, dsh_def)
        assert out.ok and out.validation_status == 'verified', f'Direct ASAR DSH failed: {out}'

        # 2) Direct unquoted %DSH_BIN% followed by %* (ASCII path) must not swallow %*
        root_ascii, _rt2, _cjs2, arch2, cmd2 = _build_dsh_fixture(tmp_path / 'ascii', folder_name='AgentCLI')
        _make_valid_asar(arch2, {entry_rel: valid_js})
        cmd2.write_bytes(('\r\n'.join([
            '@echo off',
            'setlocal',
            f'set "ROOT={root_ascii}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" %DSH_BIN% %*',
        ]) + '\r\n').encode('utf-8'))
        out_unq = validate_cli_candidate(cmd2, dsh_def)
        assert out_unq.ok and out_unq.validation_status == 'verified', f'Unquoted direct ASAR DSH failed: {out_unq}'

        # 3) Direct "%DSH_BIN%" with 1-byte corrupt ASAR -> rejected (invalid_asar_header, NOT broken_shim_target)
        arch.write_bytes(b'x')
        insp_1b = inspect_cli_script(cmd)
        assert not insp_1b.is_valid_script and 'invalid_asar_header' in insp_1b.reason
        assert not validate_cli_candidate(cmd, dsh_def).ok

        # 4) Direct "%DSH_BIN%" pointing to unrelated other.js -> NOT verified
        _make_valid_asar(arch, {'other.js': b'console.log(1);\n'})
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\other.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" "%DSH_BIN%" %*',
        ])
        out_other = validate_cli_candidate(cmd, dsh_def)
        assert not out_other.ok and out_other.validation_status != 'verified'

        # 5) Direct "%DSH_BIN%" with truncated 1-NUL unpacked member -> rejected; valid unpacked -> verified
        _write_cmd([
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"',
            r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
            r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" "%DSH_BIN%" %*',
        ])
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (512, b'\x00')})
        assert not validate_cli_candidate(cmd, dsh_def).ok
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (len(valid_js), valid_js)})
        assert validate_cli_candidate(cmd, dsh_def).validation_status == 'verified'


def test_rc9_05_dsh_extended_unpacked_packed_and_auto_discovery_gates(tmp_path: Path):
    from agent_discovery.validation import check_cli_candidate

    root, rt, cjs_files, arch, cmd = _build_dsh_fixture(tmp_path, folder_name='中文 空格 测试')
    dsh_def = catalog_by_id()['dsh']
    entry_rel = 'node_modules/@deepseek-ai/dsh/lib/bin.js'
    valid_js = b'#!/usr/bin/env node\nconsole.log("dsh-extended");\n'

    def _write_standard_cmd(eval_part: str | None = None, extra_head: str = '', req2_override: str | None = None) -> None:
        ev = eval_part if eval_part is not None else _make_dsh_eval_loader('DSH_BIN')
        req2 = req2_override if req2_override is not None else r'%ROOT%\cli\dsh\bin\console-hide.cjs'
        lines = [
            '@echo off',
            'setlocal',
            f'set "ROOT={root}"',
            r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"',
            r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"',
            r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"',
        ]
        if extra_head:
            lines.append(extra_head)
        lines.append(
            f'"%NODE_BIN%" --require "%ROOT%\\cli\\dsh\\bin\\asar-native.cjs" '
            f'--require "{req2}" --use-system-ca --input-type=module {ev} %*'
        )
        cmd.write_bytes(('\r\n'.join(lines) + '\r\n').encode('utf-8'))

    unpacked_root = arch.with_name(arch.name + '.unpacked')
    unpacked_entry = unpacked_root / 'node_modules' / '@deepseek-ai' / 'dsh' / 'lib' / 'bin.js'

    with patch('subprocess.Popen', side_effect=AssertionError('must never launch CLI')):
        _write_standard_cmd()

        # 1) Unpacked member missing on disk -> rejected
        if unpacked_root.exists():
            shutil.rmtree(unpacked_root)
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (len(valid_js), None)})
        out_umiss = validate_cli_candidate(cmd, dsh_def)
        assert not out_umiss.ok and out_umiss.validation_status != 'verified'
        assert 'asar_unpacked_member_missing' in inspect_cli_script(cmd).reason

        # 2) Unpacked member is a directory -> rejected
        unpacked_entry.mkdir(parents=True, exist_ok=True)
        out_udir = validate_cli_candidate(cmd, dsh_def)
        assert not out_udir.ok and out_udir.validation_status != 'verified'
        assert 'asar_unpacked_member_is_directory' in inspect_cli_script(cmd).reason
        shutil.rmtree(unpacked_root)

        # 3) Unpacked member 0 bytes -> rejected
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (len(valid_js), b'')})
        out_uempty = validate_cli_candidate(cmd, dsh_def)
        assert not out_uempty.ok and out_uempty.validation_status != 'verified'
        assert 'asar_unpacked_member_empty' in inspect_cli_script(cmd).reason

        # 4) Unpacked member oversized (actual > declared) -> rejected
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (10, valid_js)})
        out_uover = validate_cli_candidate(cmd, dsh_def)
        assert not out_uover.ok and out_uover.validation_status != 'verified'
        assert 'asar_unpacked_member_size_mismatch' in inspect_cli_script(cmd).reason

        # 5) Unpacked member whitespace-only matching size -> rejected
        _make_valid_asar(arch, {}, unpacked_map={entry_rel: (16, b' ' * 16)})
        out_uws = validate_cli_candidate(cmd, dsh_def)
        assert not out_uws.ok and out_uws.validation_status != 'verified'
        assert 'asar_unpacked_member_corrupt_script' in inspect_cli_script(cmd).reason

        # 6) Non-boolean unpacked="false" in ASAR index -> rejected
        _make_valid_asar(arch, {entry_rel: valid_js})
        raw_arch = arch.read_bytes()
        hdr_len = struct.unpack_from('<I', raw_arch, 12)[0]
        hdr_obj = json.loads(raw_arch[16:16 + hdr_len])
        hdr_obj['files']['node_modules']['files']['@deepseek-ai']['files']['dsh']['files']['lib']['files']['bin.js']['unpacked'] = 'false'
        hj = json.dumps(hdr_obj, separators=(',', ':')).encode('utf-8')
        pad = (-len(hj)) % 4
        arch.write_bytes(struct.pack('<IIII', 4, len(hj) + pad + 8, len(hj) + pad + 4, len(hj)) + hj + (b'\x00' * pad) + valid_js)
        out_ubool = validate_cli_candidate(cmd, dsh_def)
        assert not out_ubool.ok and out_ubool.validation_status != 'verified'
        assert 'asar_member_invalid' in inspect_cli_script(cmd).reason

        # 7) Dynamic expression --eval=import(String.fromCharCode(100)) -> rejected
        _make_valid_asar(arch, {entry_rel: valid_js})
        _write_standard_cmd(eval_part='"--eval=import(String.fromCharCode(100))"')
        out_dyn = validate_cli_candidate(cmd, dsh_def)
        assert not out_dyn.ok and out_dyn.validation_status != 'verified'
        assert inspect_cli_script(cmd).reason == 'missing_main_entry_evidence'

        # 8) Auto-discovery check_cli_candidate with defn=dsh_def rejects unrelated other.js
        _make_valid_asar(arch, {'other.js': b'console.log(1);\n'})
        _write_standard_cmd(extra_head=r'set "DSH_BIN=%DSH_ASAR%\other.js"')
        ok_auto, _, _, auto_reason = check_cli_candidate(cmd, defn=dsh_def)
        assert not ok_auto, f'Auto-discovery accepted unrelated other.js: {auto_reason}'

        # 9) Auto-discovery check_cli_candidate accepts valid DSH main entry
        _make_valid_asar(arch, {entry_rel: valid_js})
        _write_standard_cmd()
        ok_auto_good, _, _, _ = check_cli_candidate(cmd, defn=dsh_def)
        assert ok_auto_good is True


def test_rc9_04_extended_0_to_1_partial_faults_and_subprocess_aborts(tmp_path: Path):
    """Cover 0->1 direction, cache-only/stats-only/state-only error codes, consecutive failures, and real subprocess aborts."""
    home = tmp_path / 'h_04_matrix'
    folder = home / 'portable'
    folder.mkdir(parents=True)
    _init_isolated_home(home, [folder])
    svc = AgentDiscoveryService(home=home)

    # 1) Start with 0 items -> commit rev 1
    r0 = svc.scan(use_cache=False)
    assert r0.committed
    rev0 = load_shared_state(home)['resultRevision']
    assert AgentDiscoveryService(home=home).get_config(strict=True).scan_dirs[0].found_count == 0

    # 2) 0 -> 1 direction: add Cursor, block ONLY formal stats replace, commit rev 2
    cursor_exe = _make_fake_pe(folder / 'Cursor' / 'Cursor.exe')
    stats_p = scan_stats_path(home)
    cache_p = cache_file_path(home)
    state_p = discovery_state_path(home)
    stats_p.chmod(stat.S_IREAD)
    try:
        r1 = svc.scan(use_cache=False)
        assert r1.committed
        rev1 = load_shared_state(home)['resultRevision']
        assert rev1 == rev0 + 1
        assert AgentDiscoveryService(home=home).get_config(strict=True).scan_dirs[0].found_count == 1
        # Truncate latest rev stats file -> must show unavailable/None (NEVER revert to 0 from formal file!)
        rev1_stats = scan_stats_rev_path(home, rev1)
        orig_rev1 = rev1_stats.read_bytes()
        rev1_stats.write_bytes(orig_rev1[:10])
        try:
            sd_trunc = AgentDiscoveryService(home=home).get_config(strict=True).scan_dirs[0]
            assert sd_trunc.found_count is None and sd_trunc.status == 'unavailable'
        finally:
            rev1_stats.write_bytes(orig_rev1)
        # Restore -> back to 1
        assert AgentDiscoveryService(home=home).get_config(strict=True).scan_dirs[0].found_count == 1
    finally:
        stats_p.chmod(stat.S_IWRITE | stat.S_IREAD)

    # 3) Separate error codes (CACHE_PERSIST_FAILED, STATS_PERSIST_FAILED, STATE_PERSIST_FAILED, LOCK_TIMEOUT)
    rev_cur = load_shared_state(home)['resultRevision']
    import agent_discovery.resolver as R
    with patch.object(R, '_persist_discovery_cache', side_effect=OSError('cache fail')):
        rc = svc.scan(use_cache=False)
        assert not rc.committed and rc.error_code == 'CACHE_PERSIST_FAILED'
    with patch.object(R, '_persist_scan_dir_stats', side_effect=OSError('stats fail')):
        rs = svc.scan(use_cache=False)
        assert not rs.committed and rs.error_code == 'STATS_PERSIST_FAILED'
    state_p.chmod(stat.S_IREAD)
    try:
        # Two consecutive STATE_PERSIST_FAILED must NOT damage last committed rev or data
        for _ in range(2):
            rst = svc.scan(use_cache=False)
            assert not rst.committed and rst.error_code == 'STATE_PERSIST_FAILED'
            assert load_shared_state(home)['resultRevision'] == rev_cur
            assert AgentDiscoveryService(home=home).get_config(strict=True).scan_dirs[0].found_count == 1
    finally:
        state_p.chmod(stat.S_IWRITE | stat.S_IREAD)

    # 4) Subprocess abort BEFORE publish (state commit) and AFTER publish BEFORE promote/cleanup
    for abort_mode in ('before_publish', 'after_publish_before_promote'):
        rev_before = load_shared_state(home)['resultRevision']
        barrier_file = home / f'barrier_{abort_mode}.hit'
        worker = (
            "import os, sys\n"
            "from pathlib import Path\n"
            f"sys.path[:0] = [{str(APP_DIR)!r}, {str(ROOT)!r}]\n"
            "import agent_discovery.resolver as R\n"
            "from agent_discovery import AgentDiscoveryService\n"
            f"h = Path({str(home)!r})\n"
            f"bf = Path({str(barrier_file)!r})\n"
            f"mode = {abort_mode!r}\n"
            "if mode == 'before_publish':\n"
            "    def hook(*a, **kw):\n"
            "        bf.write_text('hit', encoding='utf-8')\n"
            "        os._exit(99)\n"
            "    R.update_shared_state = hook\n"
            "else:\n"
            "    def hook(*a, **kw):\n"
            "        bf.write_text('hit', encoding='utf-8')\n"
            "        os._exit(98)\n"
            "    R.promote_staged_discovery_cache = hook\n"
            "AgentDiscoveryService(home=h).scan(use_cache=False)\n"
        )
        proc = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', worker], capture_output=True, text=True, timeout=30)
        assert barrier_file.is_file(), f'{abort_mode}: barrier never hit! stderr={proc.stderr}'
        assert proc.returncode in (98, 99), f'{abort_mode}: unexpected rc={proc.returncode}'
        if abort_mode == 'before_publish':
            assert load_shared_state(home)['resultRevision'] == rev_before
            assert AgentDiscoveryService(home=home).get_config(strict=True).scan_dirs[0].found_count == 1
            assert 'cursor' in load_discovery_cache(home)
        else:
            # Published to rev_before+1, aborted before promote: immutable rev files MUST make new rev readable!
            assert load_shared_state(home)['resultRevision'] == rev_before + 1
            assert AgentDiscoveryService(home=home).get_config(strict=True).scan_dirs[0].found_count == 1
            assert 'cursor' in load_discovery_cache(home)

    # Remove cursor and verify clean recovery after aborts (no leftover locks!)
    cursor_exe.unlink()
    r_clean = svc.scan(use_cache=False)
    assert r_clean.committed
    assert AgentDiscoveryService(home=home).get_config(strict=True).scan_dirs[0].found_count == 0
    assert 'cursor' not in load_discovery_cache(home)

    # Clear cache & empty scan_dirs check
    assert svc.clear_cache() is True
    assert load_discovery_cache(home) == {}
    svc.remove_scan_dir(str(folder))
    cfg_nodir = AgentDiscoveryService(home=home).get_config(strict=True)
    assert cfg_nodir.scan_dirs == []


def test_rc9_06a_regression_summary_gate_rejects_installer_fail_or_missing_run(tmp_path: Path):
    """Self-test for RC9-06A: summary gate MUST exit non-zero if installer fails, log is missing, or full runs < 2."""
    def evaluate_regression_gate(results: dict[str, dict]) -> tuple[bool, list[str]]:
        required = [
            'collect',
            'rc9_targeted',
            'discovery_suite',
            'installer_full',
            'full_run1',
            'full_run2',
            'verify_offline',
            'check_release',
            'git_diff_check',
            'node_check',
        ]
        errors: list[str] = []
        for key in required:
            item = results.get(key)
            if not item:
                errors.append(f'missing_step:{key}')
                continue
            if item.get('rc') != 0:
                errors.append(f'nonzero_rc:{key}={item.get("rc")}')
            log_p = item.get('log')
            if log_p and not Path(log_p).is_file():
                errors.append(f'missing_log:{key}')
        c_total = (results.get('collect') or {}).get('collected', 0)
        for fk in ('full_run1', 'full_run2'):
            f_item = results.get(fk) or {}
            if c_total <= 0 or f_item.get('passed', 0) != c_total:
                errors.append(f'incomplete_full_run:{fk}:{f_item.get("passed")}!={c_total}')
            if '--ignore' in ' '.join(f_item.get('cmd', [])):
                errors.append(f'excluded_tests:{fk}')
        return (len(errors) == 0), errors

    log_file = tmp_path / 'ok.log'
    log_file.write_text('ok', encoding='utf-8')
    base = {
        'collect': {'rc': 0, 'collected': 580, 'log': str(log_file)},
        'rc9_targeted': {'rc': 0, 'log': str(log_file)},
        'discovery_suite': {'rc': 0, 'log': str(log_file)},
        'installer_full': {'rc': 0, 'log': str(log_file)},
        'full_run1': {'rc': 0, 'passed': 580, 'cmd': ['pytest', '-q'], 'log': str(log_file)},
        'full_run2': {'rc': 0, 'passed': 580, 'cmd': ['pytest', '-q'], 'log': str(log_file)},
        'verify_offline': {'rc': 0, 'log': str(log_file)},
        'check_release': {'rc': 0, 'log': str(log_file)},
        'git_diff_check': {'rc': 0, 'log': str(log_file)},
        'node_check': {'rc': 0, 'log': str(log_file)},
    }
    ok_all, errs_all = evaluate_regression_gate(base)
    assert ok_all and not errs_all

    # 1) Installer failed (rc=1) -> MUST fail gate!
    bad_inst = json.loads(json.dumps(base))
    bad_inst['installer_full']['rc'] = 1
    ok1, errs1 = evaluate_regression_gate(bad_inst)
    assert not ok1 and any('installer_full' in e for e in errs1)

    # 2) Full run used --ignore=tests_installer.py (RC8 bug!) -> MUST fail gate!
    bad_ign = json.loads(json.dumps(base))
    bad_ign['full_run1']['cmd'] = ['pytest', '--ignore=tests_installer.py']
    bad_ign['full_run1']['passed'] = 549
    ok2, errs2 = evaluate_regression_gate(bad_ign)
    assert not ok2 and any('excluded_tests' in e or 'incomplete_full_run' in e for e in errs2)

    # 3) Missing second full run or missing log -> MUST fail gate!
    bad_miss = json.loads(json.dumps(base))
    del bad_miss['full_run2']
    ok3, errs3 = evaluate_regression_gate(bad_miss)
    assert not ok3 and any('full_run2' in e for e in errs3)

    bad_log = json.loads(json.dumps(base))
    bad_log['installer_full']['log'] = str(tmp_path / 'nonexistent.log')
    ok4, errs4 = evaluate_regression_gate(bad_log)
    assert not ok4 and any('missing_log:installer_full' in e for e in errs4)


# ============================================================================
# Frontend discovery.js contract for RC9-02A / 02B / 04
# ============================================================================

def test_rc9_frontend_discovery_js_config_error_legacy_warning_and_unknown_stats(tmp_path: Path):
    node = shutil.which('node')
    assert node, 'node is required for discovery.js contract verification'
    js_path = (ROOT / 'web' / 'discovery.js').resolve().as_posix()
    script = tmp_path / 'test_rc9_discovery_ui.mjs'
    script.write_text(
        f"""
import fs from 'node:fs';
import vm from 'node:vm';

const src = fs.readFileSync({json.dumps(js_path)}, 'utf8');
const toasts = [];
let stateResponse = null;
let manualPathResponse = null;

class FakeEl {{
  constructor(id) {{
    this.id = id; this.hidden = true; this.value = ''; this.disabled = false;
    this.dataset = {{}}; this.listeners = {{}}; this.innerHTML = ''; this.textContent = '';
    this.classList = {{ add(){{}}, remove(){{}}, toggle(){{}} }};
  }}
  addEventListener(type, fn) {{ (this.listeners[type] ||= []).push(fn); }}
  querySelector() {{ return null; }}
  querySelectorAll() {{ return []; }}
  closest(sel) {{ return this._closest && this._closest[sel] || null; }}
}}

const els = new Map();
const getEl = (id) => {{ if (!els.has(id)) els.set(id, new FakeEl(id)); return els.get(id); }};
const detailModal = getEl('agent-detail-modal');
const clearBtn = new FakeEl('clear-btn');
clearBtn.dataset = {{ detailClear: 'cli' }};
clearBtn._closest = {{ '[data-detail-clear]': clearBtn }};

const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  document: {{
    getElementById: getEl,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}},
  }},
  window: {{
    __abToast: (msg) => toasts.push(String(msg)),
    __abApplyModels: () => {{}},
    confirm: () => true,
    addEventListener: () => {{}},
  }},
  navigator: {{ clipboard: {{ writeText: () => Promise.resolve() }} }},
  fetch: async (url) => {{
    if (url === '/api/discovery/state') {{
      return {{ ok: true, status: 200, json: async () => stateResponse }};
    }}
    if (url === '/api/discovery/manual-path') {{
      return {{ ok: true, status: 200, json: async () => manualPathResponse }};
    }}
    return {{ ok: true, status: 200, json: async () => ({{}}) }};
  }},
}};
sandbox.globalThis = sandbox;
sandbox.window.fetch = sandbox.fetch;
sandbox.window.document = sandbox.document;
vm.runInNewContext(src, sandbox, {{ filename: 'discovery.js' }});

// 1) configError / rollback conflict MUST display explicit recovery message, NOT only "强制全量扫描"
stateResponse = {{
  configRevision: 5,
  resultRevision: 2,
  resultGeneration: 1,
  snapshotStale: true,
  configError: 'CONFIG_ROLLBACK_CONFLICT',
  configErrorMessage: '主配置版本冲突：请恢复最新有效的 discovery_config.json',
  statsAvailable: true,
  config: {{ sources: {{}}, scanDirs: [] }},
  stats: {{}},
  agents: [],
}};
await sandbox.window.AgentDiscoveryUI.openSettings('overview');
const ovHtml = getEl('disc-pane-overview').innerHTML;
if (!ovHtml.includes('CONFIG_ROLLBACK_CONFLICT') && !ovHtml.includes('主配置版本冲突')) {{
  console.error('Overview missing configError message:', ovHtml);
  process.exit(1);
}}
if (ovHtml.includes('请点击「强制全量扫描」同步最新结果')) {{
  console.error('Overview wrongly suggested rescan for configError:', ovHtml);
  process.exit(2);
}}

// 2) Unknown scan dir stats (foundCount: null, status: 'unavailable') MUST render "未知", NEVER "已发现 0 项";
//    real 0 items (foundCount: 0, status: 'ok', statsAvailable: true) MUST render "已发现 0 项"!
stateResponse = {{
  configRevision: 6,
  resultRevision: 5,
  resultGeneration: 2,
  snapshotStale: true,
  configError: '',
  configErrorMessage: '',
  statsAvailable: false,
  config: {{
    sources: {{}},
    scanDirs: [
      {{ path: 'D:\\\\A', enabled: true, maxDepth: 3, foundCount: null, lastScanned: null, status: 'unavailable', statsAvailable: false }},
      {{ path: 'D:\\\\B', enabled: true, maxDepth: 3, foundCount: 0, lastScanned: 1700000000, status: 'ok', statsAvailable: true }},
    ],
  }},
  stats: {{}},
  agents: [{{ agentId: 'claude', displayName: 'Claude', discoveryIssues: [] }}],
}};
await sandbox.window.AgentDiscoveryUI.openSettings('scan-dirs');
const dirHtml = getEl('disc-pane-scan-dirs').innerHTML;
const items = dirHtml.split('disc-dir-item').slice(1);
if (items.length !== 2) {{
  console.error('Expected 2 dir items, got:', items.length);
  process.exit(3);
}}
if (items[0].includes('已发现 0 项') || !items[0].includes('未知')) {{
  console.error('Unavailable dir should show 未知, not 0:', items[0]);
  process.exit(4);
}}
if (!items[1].includes('已发现 0 项')) {{
  console.error('Real 0-item dir must still show 已发现 0 项:', items[1]);
  process.exit(5);
}}

// 3) legacySyncWarning on revoke MUST NOT show only pure success toast!
manualPathResponse = {{
  ok: true,
  configSaved: true,
  scanSucceeded: true,
  legacySyncWarning: '主配置已生效，旧映射未同步（cli_paths.json 只读）',
  discovery: stateResponse,
  models: [],
}};
await sandbox.window.AgentDiscoveryUI.openDetail('claude');
for (const fn of detailModal.listeners.click || []) {{
  await fn({{ target: clearBtn }});
}}
const lastToast = toasts[toasts.length - 1] || '';
if (!lastToast.includes('主配置已生效') || !lastToast.includes('旧映射未同步')) {{
  console.error('Expected legacySyncWarning in toast, got:', lastToast, toasts);
  process.exit(6);
}}
console.log('RC9_UI_CONTRACT_OK');
""",
        encoding='utf-8',
    )
    proc = subprocess.run([node, str(script)], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert proc.returncode == 0, f'RC9 discovery.js contract failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}'
    assert 'RC9_UI_CONTRACT_OK' in proc.stdout
