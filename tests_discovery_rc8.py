"""RC8 regression suite covering RC8-02A, RC8-02B, RC8-04, RC8-05, and RC8-06."""
from __future__ import annotations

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
from zipfile import ZipFile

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
    config_path,
    discovery_state_path,
    legacy_cli_paths_file,
    load_discovery_config,
    load_scan_dir_stats,
    load_shared_state,
    save_discovery_config,
    scan_stats_path,
)
from agent_discovery.path_cache import (  # noqa: E402
    cache_file_path,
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
    return path


def _make_valid_asar(path: Path, files_map: dict[str, bytes]) -> Path:
    """Build a spec-compliant Electron ASAR archive using Chromium Pickle framing."""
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
    header_json = json.dumps(tree, separators=(',', ':')).encode('utf-8')
    # Chromium Pickle alignment: 4-byte aligned string payload
    pad = (4 - (len(header_json) % 4)) % 4
    header_pickle_payload_len = 4 + len(header_json) + pad
    header_pickle = struct.pack('<II', header_pickle_payload_len, len(header_json)) + header_json + (b'\x00' * pad)
    size_pickle = struct.pack('<II', 4, len(header_pickle))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(size_pickle + header_pickle + b''.join(payload_chunks))
    return path


def _make_verified_claude_fixture(home: Path) -> Path:
    npm = home / 'npm'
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


def _init_isolated_home(home: Path, scan_dir: Path | None = None) -> DiscoveryConfig:
    cfg = DiscoveryConfig()
    cfg.sources = dict.fromkeys(cfg.sources, False)
    if scan_dir is not None:
        cfg.scan_dirs = [ScanDirConfig(path=str(scan_dir), max_depth=3)]
    return save_discovery_config(cfg, home)


def _start_loopback_server(home: Path, monkeypatch):
    import backend_server as bs
    import uvicorn

    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('APPDATA', str(home / 'Roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(home / 'Local'))
    monkeypatch.setenv('AGENT_BENCH_HOME', str(home / '.agent-bench'))
    (home / 'Roaming').mkdir(exist_ok=True)
    (home / 'Local').mkdir(exist_ok=True)

    # Ensure module-level USER_HOME and service point to isolated home
    import agent_registry as ar
    import bench_core as bc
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


def _http_post(port: int, path: str, body: dict, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    hdrs = {'Content-Type': 'application/json'}
    if headers:
        hdrs.update(headers)
    con = http.client.HTTPConnection('127.0.0.1', port, timeout=25)
    try:
        con.request('POST', path, json.dumps(body), hdrs)
        resp = con.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw) if raw else {}
    finally:
        con.close()


# ============================================================================
# RC8-02A: Corrupted/unreadable config must stop partial edits & preserve bytes
# ============================================================================

def test_rc8_02a_corrupted_config_stops_partial_edits_and_preserves_bytes(tmp_path: Path, monkeypatch):
    home = tmp_path / 'home_02a'
    home.mkdir()
    _init_isolated_home(home)
    cmd = _make_verified_claude_fixture(home)

    state, svc, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        svc.set_manual_path('claude', 'cli', str(cmd))
        assert svc.scan(use_cache=False).committed

        cfg_file = config_path(home)
        legacy_file = legacy_cli_paths_file(home)
        state_file = discovery_state_path(home)
        cache_file = cache_file_path(home)

        good_bytes = cfg_file.read_bytes()
        orig_legacy = legacy_file.read_bytes()
        orig_state = state_file.read_bytes()
        orig_cache = cache_file.read_bytes()

        good_obj = json.loads(good_bytes.decode('utf-8'))
        wrong_type_obj = dict(good_obj)
        wrong_type_obj['manualCliPaths'] = ['invalid']
        bad_conf_obj = dict(good_obj)
        bad_conf_obj['manualConfirmations'] = {'claude:cli': {'normalizedPath': 123, 'fingerprint': None}}

        corruption_cases = [
            ('truncated', good_bytes[:-3]),
            ('wrong_manual_type', json.dumps(wrong_type_obj).encode('utf-8')),
            ('bad_confirmations', json.dumps(bad_conf_obj).encode('utf-8')),
        ]

        try:
            for label, damaged in corruption_cases:
                cfg_file.write_bytes(damaged)
                damaged_sha = hashlib.sha256(damaged).hexdigest()

                inv = state.BC.resolve_agent_invocation('claude', 'cli')
                assert inv.failure_code == 'CONFIG_READ_ERROR', f'{label}: expected CONFIG_READ_ERROR, got {inv}'
                assert not inv.executable

                # 1) POST /api/discovery/config (rescan=False & rescan=True)
                for rescan_flag in (False, True):
                    code, data = _http_post(port, '/api/discovery/config', {
                        'excludedDirNames': ['temp'],
                        'rescan': rescan_flag,
                    })
                    assert code not in (200, 422), f'{label} rescan={rescan_flag}: unexpected HTTP {code} {data}'
                    assert data.get('ok') is False, f'{label}: ok should be False: {data}'
                    assert data.get('configSaved') is False, f'{label}: configSaved must be False: {data}'
                    assert data.get('scanStarted') is False, f'{label}: scanStarted must be False: {data}'
                    assert data.get('scanSucceeded') is False, f'{label}: scanSucceeded must be False: {data}'
                    assert data.get('errorCode') == 'CONFIG_READ_ERROR', f'{label}: wrong errorCode: {data}'
                    assert hashlib.sha256(cfg_file.read_bytes()).hexdigest() == damaged_sha, f'{label}: config bytes overwritten!'
                    assert legacy_file.read_bytes() == orig_legacy, f'{label}: legacy file mutated!'
                    assert state_file.read_bytes() == orig_state, f'{label}: shared state mutated!'
                    assert cache_file.read_bytes() == orig_cache, f'{label}: cache mutated!'

                # 2) Other write endpoints must also refuse and preserve bytes
                for endpoint, body, extra_hdrs in (
                    ('/api/discovery/scan-dirs', {'action': 'add', 'path': str(home / 'extra'), 'rescan': False}, None),
                    ('/api/discovery/scan-dirs', {'action': 'remove', 'path': str(home / 'extra'), 'rescan': False}, None),
                    ('/api/discovery/manual-path', {'agentId': 'claude', 'channel': 'cli', 'path': ''}, None),
                    ('/api/discovery/preferred-instance', {'agentId': 'claude', 'channel': 'cli', 'path': str(cmd)}, None),
                    ('/api/agents/cli-path', {'agent': 'claude', 'path': ''}, {'X-Bench-Fingerprint': '1'}),
                ):
                    code, data = _http_post(port, endpoint, body, headers=extra_hdrs)
                    assert code not in (200, 422), f'{label} {endpoint}: unexpected HTTP {code} {data}'
                    assert data.get('ok') is False and data.get('configSaved') is False
                    assert data.get('errorCode') == 'CONFIG_READ_ERROR', f'{label} {endpoint}: {data}'
                    assert hashlib.sha256(cfg_file.read_bytes()).hexdigest() == damaged_sha

                # 3) Scan must NOT fall back to default sources when config is corrupted
                code, scan_data = _http_post(port, '/api/discovery/scan', {'mode': 'full'})
                assert scan_data.get('ok') is False
                assert scan_data.get('scanSucceeded') is False
                assert scan_data.get('errorCode') == 'CONFIG_READ_ERROR'
                assert hashlib.sha256(cfg_file.read_bytes()).hexdigest() == damaged_sha
        finally:
            cfg_file.write_bytes(good_bytes)

        # After restoring original bytes, manual path and 0 active sources are intact, and partial edit succeeds!
        restored = load_discovery_config(home, strict=True)
        assert restored.manual_cli_paths.get('claude') == str(cmd)
        assert sum(restored.sources.values()) == 0

        code, ok_data = _http_post(port, '/api/discovery/config', {
            'excludedDirNames': ['temp'],
            'rescan': False,
        })
        assert code == 200 and ok_data.get('ok') is True and ok_data.get('configSaved') is True
        after = load_discovery_config(home, strict=True)
        assert after.excluded_dir_names == ['temp']
        assert after.manual_cli_paths.get('claude') == str(cmd)
        assert sum(after.sources.values()) == 0
    finally:
        _stop_loopback_server(state, server, thread, sock)


# ============================================================================
# RC8-02B: Legacy cli_paths.json only for true 1.1.4 first-time migration
# ============================================================================

def test_rc8_02b_legacy_mapping_only_for_true_114_migration(tmp_path: Path, monkeypatch):
    import agent_registry as ar
    import probe_runner

    # 1) Brand-new user with no history files -> normal init allowed
    fresh_home = tmp_path / 'fresh_home'
    fresh_home.mkdir()
    fresh_cfg = load_discovery_config(fresh_home, strict=True)
    assert fresh_cfg.manual_cli_paths == {}

    # 2) True 1.1.4 user: only legacy cli_paths.json exists, no v1.1.5 state/config
    v114_home = tmp_path / 'v114_home'
    v114_home.mkdir()
    v114_cmd = _make_verified_claude_fixture(v114_home)
    v114_legacy = legacy_cli_paths_file(v114_home)
    v114_legacy.parent.mkdir(parents=True, exist_ok=True)
    v114_legacy_bytes = json.dumps({'claude': str(v114_cmd)}).encode('utf-8')
    v114_legacy.write_bytes(v114_legacy_bytes)

    migrated_cfg = load_discovery_config(v114_home, strict=True)
    assert migrated_cfg.manual_cli_paths.get('claude') == str(v114_cmd)
    assert v114_legacy.read_bytes() == v114_legacy_bytes  # original preserved

    # 3) Already migrated user: legacy sync fails (read-only), then primary config temporarily missing
    home = tmp_path / 'migrated_home'
    home.mkdir()
    _init_isolated_home(home)
    cmd = _make_verified_claude_fixture(home)

    state, svc, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        svc.set_manual_path('claude', 'cli', str(cmd))
        assert svc.scan(use_cache=False).committed
        assert state.BC.resolve_agent_invocation('claude', 'cli').validation_status == 'verified'

        legacy = legacy_cli_paths_file(home)
        cfg_file = config_path(home)
        legacy.chmod(stat.S_IREAD)
        try:
            code, data = _http_post(port, '/api/discovery/manual-path', {
                'agentId': 'claude', 'channel': 'cli', 'path': '',
            })
            assert code == 200 and data.get('ok') is True
            # Legacy file still holds stale path because it was read-only
            assert json.loads(legacy.read_bytes()).get('claude') == str(cmd)
        finally:
            legacy.chmod(stat.S_IWRITE | stat.S_IREAD)

        # Primary present: revoked!
        inv_revoked = state.BC.resolve_agent_invocation('claude', 'cli')
        assert not inv_revoked.executable
        assert probe_runner._resolve_cli_exe('claude') is None

        # Temporarily move primary config away (keeping non-zero shared configRevision / marker)
        held = home / 'primary.held'
        cfg_file.rename(held)
        try:
            assert load_shared_state(home)['configRevision'] > 0
            # Strict load MUST raise (cannot silently fall back to legacy cli_paths.json!)
            with pytest.raises(Exception):
                load_discovery_config(home, strict=True)
            # Invocation & probe & registry MUST NOT resurrect revoked path!
            inv_missing = state.BC.resolve_agent_invocation('claude', 'cli')
            assert inv_missing.failure_code == 'CONFIG_READ_ERROR', f'Resurrected path: {inv_missing}'
            assert not inv_missing.executable
            assert probe_runner._resolve_cli_exe('claude') is None
            assert ar.load_manual_cli_paths(home) == {}
            # Must NOT create a default config file or delete user's legacy cli_paths.json
            assert not cfg_file.exists()
            assert legacy.is_file()
            # Brand-new service instance must also not resurrect
            peer = AgentDiscoveryService(home=home)
            assert peer.get_config().manual_cli_paths == {}
        finally:
            held.rename(cfg_file)

        # After restoring primary config, revocation remains active
        inv_after = state.BC.resolve_agent_invocation('claude', 'cli')
        assert not inv_after.executable
        assert probe_runner._resolve_cli_exe('claude') is None
    finally:
        _stop_loopback_server(state, server, thread, sock)


# ============================================================================
# RC8-04: Consecutive write failures must preserve the last committed revision
# ============================================================================

def test_rc8_04_consecutive_write_failures_preserve_last_committed_revision(tmp_path: Path):
    home = tmp_path / 'home_04'
    folder = home / 'portable'
    folder.mkdir(parents=True)
    _init_isolated_home(home, scan_dir=folder)
    svc = AgentDiscoveryService(home=home)

    cursor_exe = _make_fake_pe(folder / 'Cursor' / 'Cursor.exe')
    # Step A: normal commit with Cursor present
    res_a = svc.scan(use_cache=False)
    assert res_a.committed
    rev_n = load_shared_state(home)['resultRevision']
    assert 'cursor' in load_discovery_cache(home)
    assert AgentDiscoveryService(home=home).get_config().scan_dirs[0].found_count == 1

    cache_p = cache_file_path(home)
    stats_p = scan_stats_path(home)
    state_p = discovery_state_path(home)

    # Step B: remove sample, block cache & stats formal file replacement, allow shared state
    cache_p.chmod(stat.S_IREAD)
    stats_p.chmod(stat.S_IREAD)
    try:
        cursor_exe.rename(home / 'cursor.held')
        res_b = svc.scan(use_cache=False)
        assert res_b.committed, f'Step B should commit rev N+1: {res_b}'
        rev_n1 = load_shared_state(home)['resultRevision']
        assert rev_n1 == rev_n + 1
        assert 'cursor' not in load_discovery_cache(home)
        assert AgentDiscoveryService(home=home).get_config().scan_dirs[0].found_count == 0

        # Step C: keep cache & stats read-only, ALSO make shared state read-only, scan again
        state_p.chmod(stat.S_IREAD)
        try:
            res_c = svc.scan(use_cache=False)
            assert not res_c.committed
            assert res_c.error_code == 'STATE_PERSIST_FAILED'
        finally:
            state_p.chmod(stat.S_IWRITE | stat.S_IREAD)

        # CRITICAL ASSERTION (Step C + D): revision is still N+1, and cache/stats MUST NOT revert to rev N!
        assert load_shared_state(home)['resultRevision'] == rev_n1
        assert 'cursor' not in load_discovery_cache(home), 'Cache reverted to older revision N!'
        assert AgentDiscoveryService(home=home).get_config().scan_dirs[0].found_count == 0, 'Stats reverted to older revision N!'

        # Step D: verify from a brand-new subprocess reader
        code_snippet = (
            "import json, sys; from pathlib import Path; "
            f"sys.path[:0] = [{str(APP_DIR)!r}, {str(ROOT)!r}]; "
            "from agent_discovery.models import load_shared_state; "
            "from agent_discovery.path_cache import load_discovery_cache; "
            "from agent_discovery import AgentDiscoveryService; "
            f"h = Path({str(home)!r}); "
            "print(json.dumps({'rev': load_shared_state(h)['resultRevision'], "
            "'has_cursor': 'cursor' in load_discovery_cache(h), "
            "'found': AgentDiscoveryService(home=h).get_config().scan_dirs[0].found_count}))"
        )
        proc = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', '-c', code_snippet],
            capture_output=True, text=True, timeout=20, check=True,
        )
        sub_out = json.loads(proc.stdout.strip())
        assert sub_out == {'rev': rev_n1, 'has_cursor': False, 'found': 0}, f'Subprocess saw stale data: {sub_out}'
    finally:
        for p in (cache_p, stats_p, state_p):
            if p.exists():
                p.chmod(stat.S_IWRITE | stat.S_IREAD)

    # Step E: recover cleanly
    res_e = svc.scan(use_cache=False)
    assert res_e.committed
    assert load_shared_state(home)['resultRevision'] == rev_n1 + 1
    assert 'cursor' not in load_discovery_cache(home)
    assert AgentDiscoveryService(home=home).get_config().scan_dirs[0].found_count == 0


# ============================================================================
# RC8-05: DSH main archive must have verifiable ASAR structure & main entry
# ============================================================================

def test_rc8_05_dsh_archive_requires_valid_asar_structure_and_entry(tmp_path: Path):
    root = tmp_path / '样本 目录' / 'AgentCLI'
    rt = _make_fake_pe(root / 'desktop-agents' / 'Deepseek Harness Desktop' / 'runtime' / 'win32-x64' / 'DSH Tauri.exe')
    dsh_bin = root / 'cli' / 'dsh' / 'bin'
    dsh_bin.mkdir(parents=True)
    for name in ('asar-native.cjs', 'console-hide.cjs'):
        (dsh_bin / name).write_text('module.exports = {};\n', encoding='utf-8')
    cmd = root / 'cli' / 'bin' / 'dsh.cmd'
    cmd.parent.mkdir(parents=True)

    head = (
        '@echo off\r\nsetlocal\r\n'
        f'set "ROOT={root}"\r\n'
        r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"' + '\r\n'
        r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"' + '\r\n'
        r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"' + '\r\n'
    )
    import base64 as _b64
    dsh_eval_b64 = _b64.b64encode(
        b"import { pathToFileURL } from 'node:url'; await import(pathToFileURL(process.env.DSH_BIN).href);"
    ).decode('ascii')
    args = (
        r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
        r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" '
        f'--use-system-ca --input-type=module "--eval=import(\'data:text/javascript;base64,{dsh_eval_b64}\')" %*'
    )
    dsh_def = catalog_by_id()['dsh']
    arch = root / 'cli' / 'dsh' / 'dependencies' / 'dsh' / 'core.asar'
    arch.parent.mkdir(parents=True, exist_ok=True)
    cmd.write_text(head + args + '\r\n', encoding='utf-8')

    with patch('subprocess.Popen', side_effect=AssertionError('must never launch CLI')):
        # 1) Missing archive
        out = validate_cli_candidate(cmd, dsh_def)
        assert not out.ok and out.validation_status != 'verified'

        # 2) 0-byte archive
        arch.write_bytes(b'')
        out = validate_cli_candidate(cmd, dsh_def)
        assert not out.ok and out.validation_status != 'verified'

        # 3) 1-byte archive
        arch.write_bytes(b'x')
        out = validate_cli_candidate(cmd, dsh_def)
        assert not out.ok and out.validation_status != 'verified', f'1-byte asar wrongly verified: {out}'

        # 4) Truncated header
        arch.write_bytes(struct.pack('<II', 4, 100) + b'{"files')
        out = validate_cli_candidate(cmd, dsh_def)
        assert not out.ok and out.validation_status != 'verified', f'Truncated header wrongly verified: {out}'

        # 5) Empty index {"files":{}}
        _make_valid_asar(arch, {})
        out = validate_cli_candidate(cmd, dsh_def)
        assert not out.ok and out.validation_status != 'verified', f'Empty index wrongly verified: {out}'

        # 6) Valid ASAR without target member bin.js
        _make_valid_asar(arch, {'node_modules/@deepseek-ai/dsh/README.md': b'hello'})
        out = validate_cli_candidate(cmd, dsh_def)
        assert not out.ok and out.validation_status != 'verified', f'Missing target member wrongly verified: {out}'

        # 7) Truncated member payload (offset + size > file_size)
        _make_valid_asar(arch, {'node_modules/@deepseek-ai/dsh/lib/bin.js': b'console.log("dsh");\n'})
        arch.write_bytes(arch.read_bytes()[:-5])
        out = validate_cli_candidate(cmd, dsh_def)
        assert not out.ok and out.validation_status != 'verified', f'Out-of-bounds member wrongly verified: {out}'

        # 8) Unrelated valid archive in another SET var while core.asar is missing
        arch.unlink()
        other_arch = root / 'other.asar'
        _make_valid_asar(other_arch, {'index.js': b'console.log(1);'})
        cmd.write_text(head + f'set "UNRELATED={other_arch}"\r\n' + args + '\r\n', encoding='utf-8')
        out = validate_cli_candidate(cmd, dsh_def)
        assert not out.ok and out.validation_status != 'verified', f'Unrelated asar wrongly verified: {out}'

        # 9) Valid spec-compliant Electron ASAR with real entry -> verified!
        cmd.write_text(head + args + '\r\n', encoding='utf-8')
        _make_valid_asar(arch, {'node_modules/@deepseek-ai/dsh/lib/bin.js': b'#!/usr/bin/env node\nconsole.log("dsh");\n'})
        out = validate_cli_candidate(cmd, dsh_def)
        assert out.ok and out.validation_status == 'verified', f'Valid DSH ASAR rejected: {out}'


# ============================================================================
# RC8-06: Real stage_payload negative gates (never relax require_extras)
# ============================================================================

def test_rc8_06_stage_payload_negative_gates_on_isolated_copy(tmp_path: Path, monkeypatch):
    import importlib.util
    from build_release import files as release_files

    spec = importlib.util.spec_from_file_location('bi_rc8', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    bi = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bi)

    isolated = tmp_path / 'isolated_repo'
    src = set(release_files('source', include_host=False))
    rt = set(release_files('runtime', include_host=False))
    for rel in sorted(src | rt | {'release-files.txt'}):
        src_p = ROOT / rel
        if src_p.is_file():
            dst_p = isolated / rel
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_p, dst_p)

    icon = ROOT / 'installer' / 'AgentBench.ico'
    monkeypatch.setattr(bi, 'ROOT', isolated)

    # Positive: full isolated copy stages cleanly and ZIP contains required extras
    staging_ok = tmp_path / 'staging_ok'
    bi.stage_payload(staging_ok, '1.1.5', icon)
    zip_ok = tmp_path / 'ok.zip'
    bi.zip_staging(staging_ok, zip_ok)
    with ZipFile(zip_ok) as zf:
        archived = set(zf.namelist())
    for extra in bi.INSTALLER_EXTRAS:
        assert extra in archived, f'Missing extra {extra} in ZIP'

    # Negative 1: README.en.md in manifest but missing on disk
    readme_en = isolated / 'README.en.md'
    readme_en.unlink()
    with pytest.raises(FileNotFoundError, match='README\\.en\\.md'):
        bi.stage_payload(tmp_path / 'staging_neg1', '1.1.5', icon)

    # Negative 2: README.en.md removed from BOTH disk AND manifest -> require_extras still rejects!
    manifest = isolated / 'release-files.txt'
    manifest.write_text(
        ''.join(line for line in manifest.read_text('utf-8').splitlines(True) if 'README.en.md' not in line),
        encoding='utf-8',
    )
    with pytest.raises(FileNotFoundError, match='README\\.en\\.md'):
        bi.stage_payload(tmp_path / 'staging_neg2', '1.1.5', icon)


# ============================================================================
# RC8 Additional Edge Cases (02A lock/param separation, 02B 1.1.4 unknown target,
# 04 single-agent stats preservation, 05 runtime & CJS negative checks)
# ============================================================================

def test_rc8_02a_error_separation_lock_timeout_and_user_param(tmp_path: Path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    svc = AgentDiscoveryService(home=home)
    svc.update_config(sources={k: False for k in DiscoveryConfig().sources})

    cfg_file = config_path(home)
    orig_bytes = cfg_file.read_bytes()
    orig_hash = hashlib.sha256(orig_bytes).hexdigest()

    state, svc_srv, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        # 1) User parameter error (invalid action) -> 422 (NOT 409 CONFIG_READ_ERROR)
        st_422, body_422 = _http_post(port, '/api/discovery/scan-dirs', {'action': 'bogus', 'path': str(tmp_path)})
        assert st_422 == 422, f'Expected 422 for bad user param, got {st_422} {body_422}'

        # 2) Corrupted confirmation record -> 409 CONFIG_READ_ERROR, bytes untouched
        bad_conf = json.loads(orig_bytes.decode('utf-8'))
        bad_conf['manualConfirmations'] = {'claude:cli': {'normalizedPath': 123, 'fingerprint': None}}
        bad_bytes = (json.dumps(bad_conf) + '\n').encode('utf-8')
        cfg_file.write_bytes(bad_bytes)
        bad_hash = hashlib.sha256(bad_bytes).hexdigest()

        st_409, body_409 = _http_post(port, '/api/discovery/config', {'excludedDirNames': ['tmp'], 'rescan': False})
        assert st_409 == 409 and body_409.get('errorCode') == 'CONFIG_READ_ERROR'
        assert body_409.get('ok') is False and body_409.get('configSaved') is False
        assert hashlib.sha256(cfg_file.read_bytes()).hexdigest() == bad_hash

        # Restore valid config
        cfg_file.write_bytes(orig_bytes)
        assert hashlib.sha256(cfg_file.read_bytes()).hexdigest() == orig_hash

        # 3) Lock timeout -> 500 LOCK_TIMEOUT (distinct from CONFIG_READ_ERROR)
        def _raise_timeout(*args, **kwargs):
            raise TimeoutError('simulated lock contention')

        monkeypatch.setattr(svc_srv, 'update_config', _raise_timeout)
        st_lock, body_lock = _http_post(port, '/api/discovery/config', {'excludedDirNames': ['tmp'], 'rescan': False})
        assert st_lock == 500 and body_lock.get('errorCode') == 'LOCK_TIMEOUT'
        assert body_lock.get('ok') is False and body_lock.get('configSaved') is False
    finally:
        _stop_loopback_server(state, server, thread, sock)


def test_rc8_02b_true_114_unknown_target_requires_confirmation_and_keeps_legacy(tmp_path: Path, monkeypatch):
    home = tmp_path / 'home_114_unknown'
    home.mkdir()
    unknown_cmd = tmp_path / 'mystery_tool.cmd'
    unknown_cmd.write_text('@echo off\r\n"%~dp0unknown.js" %*\r\n', encoding='utf-8')
    (tmp_path / 'unknown.js').write_text('console.log("unknown");\n', encoding='utf-8')

    # Clean 1.1.4 user: ONLY cli_paths.json exists, zero v1.1.5 files
    legacy = legacy_cli_paths_file(home)
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy_content = json.dumps({'claude': str(unknown_cmd)}, ensure_ascii=False, indent=2) + '\n'
    legacy.write_text(legacy_content, encoding='utf-8')

    cfg = load_discovery_config(home, strict=True)
    assert cfg.manual_cli_paths.get('claude') == str(unknown_cmd)
    assert 'claude:cli' not in cfg.manual_confirmations
    # Original cli_paths.json is preserved
    assert legacy.read_text('utf-8') == legacy_content

    # Unknown target from 1.1.4 migration MUST NOT be auto-confirmed
    import bench_core as BC
    import agent_registry as AR
    svc = AgentDiscoveryService(home=home)
    monkeypatch.setattr(AR, 'get_discovery_service', lambda: svc)
    monkeypatch.setattr(AR, '_DISCOVERED', None)
    monkeypatch.setattr(AR, '_SCANNED', False)
    monkeypatch.setattr(AR, '_UNIFIED_RESULT', None)
    monkeypatch.setattr(BC, 'USER_HOME', home)
    inv = BC.resolve_agent_invocation('claude', 'cli', purpose='probe', require_current_validation=True)
    assert inv.failure_code == 'PENDING_CONFIRMATION', f'Unknown 1.1.4 target must require confirmation: {inv}'


def test_rc8_05_dsh_additional_negative_gates(tmp_path: Path):
    root = tmp_path / '样本 目录' / 'AgentCLI'
    rt = _make_fake_pe(root / 'desktop-agents' / 'Deepseek Harness Desktop' / 'runtime' / 'win32-x64' / 'DSH Tauri.exe')
    dsh_bin = root / 'cli' / 'dsh' / 'bin'
    dsh_bin.mkdir(parents=True)
    for name in ('asar-native.cjs', 'console-hide.cjs'):
        (dsh_bin / name).write_text('module.exports = {};\n', encoding='utf-8')
    arch = root / 'cli' / 'dsh' / 'dependencies' / 'dsh' / 'core.asar'
    arch.parent.mkdir(parents=True, exist_ok=True)
    _make_valid_asar(arch, {'node_modules/@deepseek-ai/dsh/lib/bin.js': b'console.log("ok");\n'})

    cmd = root / 'cli' / 'bin' / 'dsh.cmd'
    cmd.parent.mkdir(parents=True)
    head = (
        '@echo off\r\nsetlocal\r\n'
        f'set "ROOT={root}"\r\n'
        r'set "DSH_ASAR=%ROOT%\cli\dsh\dependencies\dsh\core.asar"' + '\r\n'
        r'set "NODE_BIN=%ROOT%\desktop-agents\Deepseek Harness Desktop\runtime\win32-x64\DSH Tauri.exe"' + '\r\n'
        r'set "DSH_BIN=%DSH_ASAR%\node_modules\@deepseek-ai\dsh\lib\bin.js"' + '\r\n'
    )
    import base64 as _b64
    dsh_eval_b64 = _b64.b64encode(
        b"import { pathToFileURL } from 'node:url'; await import(pathToFileURL(process.env.DSH_BIN).href);"
    ).decode('ascii')
    args = (
        r'"%NODE_BIN%" --require "%ROOT%\cli\dsh\bin\asar-native.cjs" '
        r'--require "%ROOT%\cli\dsh\bin\console-hide.cjs" '
        f'--use-system-ca --input-type=module "--eval=import(\'data:text/javascript;base64,{dsh_eval_b64}\')" %*'
    )
    dsh_def = catalog_by_id()['dsh']
    with patch('subprocess.Popen', side_effect=AssertionError('must never launch CLI')):
        # Missing 2nd --require CJS
        cmd.write_text(head + args.replace('console-hide.cjs', 'absent.cjs') + '\r\n', encoding='utf-8')
        assert validate_cli_candidate(cmd, dsh_def).validation_status != 'verified'
        # Unresolved var in 2nd --require
        cmd.write_text(head + args.replace(r'%ROOT%\cli\dsh\bin\console-hide.cjs', r'%RC8_UNSET%\console-hide.cjs') + '\r\n', encoding='utf-8')
        assert validate_cli_candidate(cmd, dsh_def).validation_status != 'verified'
        # Cyclic var in 2nd --require
        cmd.write_text(
            head + 'set "RC8_A=%RC8_B%"\r\nset "RC8_B=%RC8_A%"\r\n'
            + args.replace(r'%ROOT%\cli\dsh\bin\console-hide.cjs', r'%RC8_A%\console-hide.cjs') + '\r\n',
            encoding='utf-8',
        )
        assert validate_cli_candidate(cmd, dsh_def).validation_status != 'verified'
        # Missing runtime EXE
        cmd.write_text(head + args + '\r\n', encoding='utf-8')
        rt.unlink()
        assert validate_cli_candidate(cmd, dsh_def).validation_status != 'verified'
