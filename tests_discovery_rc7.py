"""RC7 regression tests proving RC7-01 through RC7-06 defects and verifying fixes."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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
import tempfile
import threading
import time
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'app') not in sys.path:
    sys.path.insert(0, str(ROOT / 'app'))

import agent_registry as AR
import backend_server as bs
import bench_core as BC
import probe_runner
from agent_discovery import AgentDiscoveryService, DiscoveryConfig, ScanDirConfig
from agent_discovery.catalog import catalog_by_id
from agent_discovery.models import (
    ManualPathValidationError,
    config_path,
    discovery_state_path,
    load_discovery_config,
    load_shared_state,
    save_discovery_config,
)
from agent_discovery.path_cache import load_discovery_cache
from agent_discovery.validation import inspect_cli_script, validate_cli_candidate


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


def _make_claude_fixture(base: Path) -> Path:
    npm = base / 'npm'
    pkg = npm / 'node_modules' / '@anthropic-ai' / 'claude-code'
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / 'package.json').write_text(
        json.dumps({'name': '@anthropic-ai/claude-code', 'bin': {'claude': 'cli.js'}}),
        encoding='utf-8',
    )
    (pkg / 'cli.js').write_text('#!/usr/bin/env node\nconsole.log("claude");\n', encoding='utf-8')
    _make_fake_pe(npm / 'node.exe')
    cmd = npm / 'claude.cmd'
    cmd.write_text(
        '@ECHO off\r\nSET dp0=%~dp0\r\n'
        '"%dp0%\\node.exe" "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n',
        encoding='utf-8',
    )
    return cmd


def _init_isolated_home(home: Path, scan_dir: Path | None = None) -> None:
    cfg = DiscoveryConfig()
    cfg.sources = dict.fromkeys(cfg.sources, False)
    if scan_dir is not None:
        cfg.scan_dirs = [ScanDirConfig(path=str(scan_dir), max_depth=3)]
    save_discovery_config(cfg, home)


def _start_loopback_server(home: Path, monkeypatch):
    svc = AgentDiscoveryService(home=home)
    monkeypatch.setattr(AR, 'USER_HOME', home)
    monkeypatch.setattr(AR, 'get_discovery_service', lambda: svc)
    monkeypatch.setattr(AR, '_DISCOVERED', {})
    monkeypatch.setattr(AR, '_SCANNED', False)
    monkeypatch.setattr(AR, '_UNIFIED_RESULT', None)
    monkeypatch.setattr(BC, 'USER_HOME', home)

    state = bs.BenchBackendState(
        use_live_host=True,
        installed=True,
        auto_weather=False,
        allow_geo_sync=False,
    )
    state.trigger_models_refresh = lambda *a, **kw: None
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(bs.create_app(state), log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    for _ in range(300):
        if server.started:
            break
        time.sleep(0.02)
    assert server.started, 'loopback uvicorn server failed to start'
    return state, server, thread, sock, port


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
        return resp.status, json.loads(resp.read().decode('utf-8'))
    finally:
        con.close()


# ============================================================================
# RC7-03: Confirmation must bind to the exact target seen by the user
# ============================================================================

def test_rc7_03_bare_confirm_rejected_across_service_and_both_http_apis(tmp_path: Path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    _init_isolated_home(home)
    state, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    try:
        wrapper = home / 'custom-wrapper.cmd'

        def write_wrapper(token: str, *, preserve_stat: tuple[int, int] | None = None) -> None:
            wrapper.write_text(f'@echo off\r\ncall {token}_runner %*\r\n', encoding='utf-8')
            if preserve_stat is not None:
                os.utime(wrapper, ns=preserve_stat)

        # Target A: initial save requires confirmation with non-empty fingerprint
        write_wrapper('alpha')
        st_a = wrapper.stat()
        code1, out1 = _http_post(port, '/api/discovery/manual-path', {
            'agentId': 'claude', 'channel': 'cli', 'path': str(wrapper),
        })
        assert code1 == 422
        assert out1.get('errorCode') == 'PENDING_CONFIRMATION'
        assert out1.get('requiresConfirmation') is True
        fp_a = out1.get('confirmationFingerprint') or ''
        assert fp_a

        # Swap A -> B with SAME length and SAME mtime!
        write_wrapper('bravo', preserve_stat=(st_a.st_atime_ns, st_a.st_mtime_ns))
        assert wrapper.stat().st_size == st_a.st_size

        # 1) Bare confirm=True (missing confirmationFingerprint) on new API MUST be rejected!
        code_bare, out_bare = _http_post(port, '/api/discovery/manual-path', {
            'agentId': 'claude', 'channel': 'cli', 'path': str(wrapper), 'confirm': True,
        })
        assert code_bare == 422, f'bare confirm=True must not save B: {code_bare} {out_bare}'
        assert out_bare.get('errorCode') == 'PENDING_CONFIRMATION'
        assert out_bare.get('configSaved') is not True
        assert 'claude' not in load_discovery_config(home, strict=True).manual_cli_paths

        # 2) Bare confirm=True on legacy /api/agents/cli-path MUST also be rejected (and missing header -> 403)
        code_no_hdr, _ = _http_post(port, '/api/agents/cli-path', {
            'agent': 'claude', 'path': str(wrapper), 'confirm': True,
        })
        assert code_no_hdr == 403
        code_leg_bare, out_leg_bare = _http_post(
            port,
            '/api/agents/cli-path',
            {'agent': 'claude', 'path': str(wrapper), 'confirm': True},
            headers={'X-Bench-Fingerprint': '1'},
        )
        assert code_leg_bare == 422, f'legacy bare confirm=True must not save B: {code_leg_bare} {out_leg_bare}'
        assert out_leg_bare.get('errorCode') == 'PENDING_CONFIRMATION'

        # 3) Service-layer bare confirm=True MUST also be rejected
        svc = state.AR.get_discovery_service()
        with pytest.raises(ManualPathValidationError) as exc_info:
            svc.set_manual_path('claude', 'cli', str(wrapper), confirm=True)
        assert exc_info.value.error_code == 'PENDING_CONFIRMATION'

        # 4) Submitting stale fp_a after A->B swap MUST be rejected and return new fp_b
        code_stale, out_stale = _http_post(port, '/api/discovery/manual-path', {
            'agentId': 'claude', 'channel': 'cli', 'path': str(wrapper),
            'confirm': True, 'confirmationFingerprint': fp_a,
        })
        assert code_stale == 422
        assert out_stale.get('errorCode') == 'PENDING_CONFIRMATION'
        fp_b = out_stale.get('confirmationFingerprint') or ''
        assert fp_b and fp_b != fp_a

        # 5) Confirming with B's exact fingerprint succeeds with valid_unverified
        code_ok, out_ok = _http_post(port, '/api/discovery/manual-path', {
            'agentId': 'claude', 'channel': 'cli', 'path': str(wrapper),
            'confirm': True, 'confirmationFingerprint': fp_b,
        })
        assert code_ok == 200 and out_ok.get('configSaved') is True
        inv = BC.resolve_agent_invocation('claude', 'cli')
        assert inv.validation_status == 'valid_unverified' and inv.executable

        # 6) Mutating B -> C after save stops both invocation and probe
        write_wrapper('charl')
        inv_after = BC.resolve_agent_invocation('claude', 'cli')
        assert inv_after.failure_code == 'PENDING_CONFIRMATION' and not inv_after.executable
        assert probe_runner._resolve_cli_exe('claude') is None
    finally:
        _stop_loopback_server(state, server, thread, sock)


def test_rc7_03_frontend_discovery_js_sends_original_confirmation_fingerprint(tmp_path: Path):
    """Verify real web/discovery.js sends original confirmationFingerprint and guards agent switch / cancel."""
    node = shutil.which('node')
    assert node, 'node is required to verify web/discovery.js confirmation contract'
    js_test = tmp_path / 'test_discovery_confirm.mjs'
    js_path = (ROOT / 'web' / 'discovery.js').resolve().as_posix()
    js_test.write_text(
        f"""
import fs from 'node:fs';
import vm from 'node:vm';

const src = fs.readFileSync({json.dumps(js_path)}, 'utf8');
const calls = [];
let confirmBehavior = () => true;

class FakeEl {{
  constructor(id) {{ this.id = id; this.hidden = true; this.value = ''; this.disabled = false; this.dataset = {{}}; this.listeners = {{}}; this.innerHTML = ''; this.textContent = ''; this.classList = {{ add(){{}}, remove(){{}}, toggle(){{}} }}; }}
  addEventListener(type, fn) {{ (this.listeners[type] ||= []).push(fn); }}
  querySelector() {{ return null; }}
  querySelectorAll() {{ return []; }}
  closest(sel) {{ return this._closest && this._closest[sel] || null; }}
}}

const els = new Map();
const getEl = (id) => {{ if (!els.has(id)) els.set(id, new FakeEl(id)); return els.get(id); }};
const detailModal = getEl('agent-detail-modal');
const saveBtn = new FakeEl('save-btn');
saveBtn.dataset = {{ detailSave: 'cli' }};
saveBtn._closest = {{ '[data-detail-save]': saveBtn }};
getEl('disc-manual-cli').value = 'C:\\\\temp\\\\unknown.cmd';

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
    confirm: (msg) => confirmBehavior(msg),
    showToast: () => {{}},
    benchApplyModels: () => {{}},
    addEventListener: () => {{}},
  }},
  navigator: {{ clipboard: {{ writeText: () => Promise.resolve() }} }},
  fetch: async (url, opts) => {{
    const body = opts && opts.body ? JSON.parse(opts.body) : null;
    if (url !== '/api/discovery/manual-path') {{
      return {{ ok: true, status: 200, json: async () => ({{ agents: [{{ agentId: 'claude', displayName: 'Claude' }}], config: {{}} }}) }};
    }}
    calls.push({{ url, body }});
    if (!body || !body.confirm) {{
      return {{
        ok: false,
        status: 422,
        json: async () => ({{
          detail: '需要确认',
          errorCode: 'PENDING_CONFIRMATION',
          requiresConfirmation: true,
          confirmationFingerprint: 'fp-original-target-A',
        }}),
      }};
    }}
    return {{
      ok: true,
      status: 200,
      json: async () => ({{ ok: true, configSaved: true, scanSucceeded: true, discovery: {{ resultGeneration: 1, agents: [] }}, models: [] }}),
    }};
  }},
}};
sandbox.globalThis = sandbox;
sandbox.window.fetch = sandbox.fetch;
sandbox.window.document = sandbox.document;
vm.runInNewContext(src, sandbox, {{ filename: 'discovery.js' }});

// 1) Open agent detail for claude so activeDetailAgent is set, confirm=true must send original fingerprint
sandbox.window.AgentDiscoveryUI.openDetail('claude');
for (const fn of detailModal.listeners.click || []) {{
  await fn({{ target: saveBtn }});
}}
if (calls.length !== 2) {{
  console.error('Expected 2 manual-path fetch calls, got', calls.length, calls);
  process.exit(1);
}}
const second = calls[1].body;
if (second.confirmationFingerprint !== 'fp-original-target-A') {{
  console.error('Missing or wrong confirmationFingerprint in second request:', second);
  process.exit(2);
}}
if (second.agentId !== 'claude' || second.channel !== 'cli' || second.confirm !== true) {{
  console.error('Unexpected confirmation payload:', second);
  process.exit(3);
}}

// 2) User cancels confirm dialog -> must NOT send second request
const beforeCancel = calls.length;
confirmBehavior = () => false;
for (const fn of detailModal.listeners.click || []) {{
  await fn({{ target: saveBtn }});
}}
if (calls.length !== beforeCancel + 1) {{
  console.error('Cancel should not send confirmation request:', calls.slice(beforeCancel));
  process.exit(4);
}}

// 3) Agent switched during confirm dialog -> must NOT send confirmation request
const beforeSwitch = calls.length;
confirmBehavior = () => {{ sandbox.window.AgentDiscoveryUI.openDetail('codex'); return true; }};
for (const fn of detailModal.listeners.click || []) {{
  await fn({{ target: saveBtn }});
}}
if (calls.length !== beforeSwitch + 1) {{
  console.error('Agent switch during confirm should abort save:', calls.slice(beforeSwitch));
  process.exit(5);
}}
console.log('FRONTEND_CONFIRM_CONTRACT_OK');
""",
        encoding='utf-8',
    )
    proc = subprocess.run([node, str(js_test)], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert proc.returncode == 0, f'discovery.js confirmation contract failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}'
    assert 'FRONTEND_CONFIRM_CONTRACT_OK' in proc.stdout


# ============================================================================
# RC7-02: Malformed config must NEVER resurrect a revoked manual path
# ============================================================================

@pytest.mark.parametrize('mutation_name,mutator', [
    ('non_empty_list', lambda d: d.__setitem__('manualCliPaths', ['invalid'])),
    ('empty_list', lambda d: d.__setitem__('manualCliPaths', [])),
    ('string_val', lambda d: d.__setitem__('manualCliPaths', 'C:\\bad.cmd')),
    ('null_val', lambda d: d.__setitem__('manualCliPaths', None)),
    ('nested_list', lambda d: d.__setitem__('manualCliPaths', {'claude': ['bad']})),
    ('sources_list', lambda d: d.__setitem__('sources', ['bad'])),
    ('confirmations_list', lambda d: d.__setitem__('manualConfirmations', ['bad'])),
    ('revision_string', lambda d: d.__setitem__('configRevision', 'not-a-number')),
])
def test_rc7_02_malformed_config_never_resurrects_revoked_path(tmp_path: Path, monkeypatch, mutation_name, mutator):
    home = tmp_path / f'home_{mutation_name}'
    home.mkdir()
    _init_isolated_home(home)
    claude_cmd = _make_claude_fixture(home)

    svc_iso = AgentDiscoveryService(home=home)
    monkeypatch.setattr(AR, 'USER_HOME', home)
    monkeypatch.setattr(AR, 'get_discovery_service', lambda: svc_iso)
    monkeypatch.setattr(AR, '_DISCOVERED', {})
    monkeypatch.setattr(AR, '_SCANNED', False)
    monkeypatch.setattr(AR, '_UNIFIED_RESULT', None)
    monkeypatch.setattr(BC, 'USER_HOME', home)

    svc_a = AR.get_discovery_service()
    svc_a.set_manual_path('claude', 'cli', str(claude_cmd))
    AR.refresh_registry(scan_host=True, use_cache=False)

    baseline = BC.resolve_agent_invocation('claude', 'cli')
    assert baseline.validation_status == 'verified' and baseline.executable

    # Peer B revokes manual path and scans; instance A does NOT rescan
    peer_b = AgentDiscoveryService(home=home)
    peer_b.set_manual_path('claude', 'cli', '')
    assert peer_b.scan(use_cache=False).committed

    clean_revoked = BC.resolve_agent_invocation('claude', 'cli')
    assert not clean_revoked.executable
    assert probe_runner._resolve_cli_exe('claude') is None

    # Now mutate valid JSON config with bad structure
    cfg_file = config_path(home)
    orig_bytes = cfg_file.read_bytes()
    obj = json.loads(orig_bytes.decode('utf-8'))
    mutator(obj)
    bad_bytes = (json.dumps(obj, indent=2) + '\n').encode('utf-8')
    cfg_file.write_bytes(bad_bytes)

    inv = BC.resolve_agent_invocation('claude', 'cli')
    assert not inv.executable, f'{mutation_name}: resurrected path {inv.executable}'
    assert inv.failure_code == 'CONFIG_READ_ERROR', f'{mutation_name}: got {inv.failure_code} / {inv.validation_status}'
    assert probe_runner._resolve_cli_exe('claude') is None
    from agent_discovery.models import InvocationError
    prompt_file = tmp_path / 'prompt.txt'
    prompt_file.write_text('hi', encoding='utf-8')
    with pytest.raises(InvocationError):
        BC.command_for('claude', 'hi', prompt_file, None, True)
    # Reading failed config must NOT overwrite the user's file
    assert cfg_file.read_bytes() == bad_bytes

    # Restoring valid config recovers immediately without restart
    cfg_file.write_bytes(orig_bytes)
    inv_recovered = BC.resolve_agent_invocation('claude', 'cli')
    assert not inv_recovered.executable
    assert inv_recovered.failure_code != 'CONFIG_READ_ERROR'


# ============================================================================
# RC7-04: Persistence, response, and cross-instance visibility consistency
# ============================================================================

def test_rc7_04_readonly_state_manual_path_consistent_response_and_visibility(tmp_path: Path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    _init_isolated_home(home)
    claude_cmd = _make_claude_fixture(home)
    state, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    st_file = discovery_state_path(home)
    try:
        # Ensure discovery_state.json exists
        code0, _ = _http_post(port, '/api/discovery/scan', {'mode': 'full'})
        assert code0 == 200
        assert st_file.is_file()

        st_file.chmod(stat.S_IREAD)
        try:
            code, out = _http_post(port, '/api/discovery/manual-path', {
                'agentId': 'claude', 'channel': 'cli', 'path': str(claude_cmd),
            })
            disk_has = 'claude' in load_discovery_config(home, strict=True).manual_cli_paths
            inv = BC.resolve_agent_invocation('claude', 'cli')
            route_ok = bool(inv.executable)
            # Consistency invariant: configSaved MUST match actual disk & routing state!
            assert bool(out.get('configSaved')) == disk_has, f'Mismatch configSaved={out.get("configSaved")} vs disk={disk_has}: {out}'
            assert bool(out.get('configSaved')) == route_ok, f'Mismatch configSaved={out.get("configSaved")} vs route={route_ok}: {out}'
            assert out.get('errorCode') == 'STATE_PERSIST_FAILED'
            assert out.get('ok') is False
        finally:
            st_file.chmod(stat.S_IWRITE | stat.S_IREAD)
    finally:
        _stop_loopback_server(state, server, thread, sock)


def test_rc7_04_uncommitted_scan_cache_and_stats_invisible_to_readers(tmp_path: Path):
    home = tmp_path / 'home'
    folder = home / 'portable'
    folder.mkdir(parents=True)
    _init_isolated_home(home, scan_dir=folder)

    svc = AgentDiscoveryService(home=home)
    res1 = svc.scan(use_cache=False)
    assert res1.committed and load_shared_state(home)['resultRevision'] == 1
    assert 'cursor' not in load_discovery_cache(home)
    assert AgentDiscoveryService(home=home).get_config().scan_dirs[0].found_count == 0

    # Add Cursor sample, make discovery_state.json read-only
    _make_fake_pe(folder / 'Cursor' / 'Cursor.exe')
    st_file = discovery_state_path(home)
    st_file.chmod(stat.S_IREAD)
    try:
        fail = svc.scan(use_cache=False)
        assert not fail.committed
        assert fail.error_code == 'STATE_PERSIST_FAILED'
        assert load_shared_state(home)['resultRevision'] == 1
        # BEFORE rescan: other readers MUST NOT see uncommitted Cursor cache or stats=1!
        assert 'cursor' not in load_discovery_cache(home), 'uncommitted cache leaked to reader!'
        assert AgentDiscoveryService(home=home).get_config().scan_dirs[0].found_count == 0, 'uncommitted stats leaked to second instance!'
    finally:
        st_file.chmod(stat.S_IWRITE | stat.S_IREAD)

    # Recovery: single normal scan commits revision 2 cleanly
    rec = svc.scan(use_cache=False)
    assert rec.committed and load_shared_state(home)['resultRevision'] == 2
    assert 'cursor' in load_discovery_cache(home)
    assert AgentDiscoveryService(home=home).get_config().scan_dirs[0].found_count == 1


# ============================================================================
# RC7-01: HTTP request result attribution under interleaved completion
# ============================================================================

def test_rc7_01_http_interleaved_requests_preserve_own_scan_outcome(tmp_path: Path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    _init_isolated_home(home)
    state, server, thread, sock, port = _start_loopback_server(home, monkeypatch)
    st_file = discovery_state_path(home)
    try:
        # Baseline scan
        c0, _ = _http_post(port, '/api/discovery/scan', {'mode': 'full'})
        assert c0 == 200

        # Scenario 1: A fails (STATE_PERSIST_FAILED), B succeeds before A returns HTTP response
        orig_refresh = state.refresh_agent_icons
        ready, go = threading.Event(), threading.Event()

        def delay_first(*a, **kw):
            res = orig_refresh(*a, **kw)
            if not ready.is_set():
                ready.set()
                assert go.wait(20)
            return res

        state.refresh_agent_icons = delay_first
        try:
            with ThreadPoolExecutor(1) as pool:
                st_file.chmod(stat.S_IREAD)
                try:
                    fut_a = pool.submit(_http_post, port, '/api/discovery/scan', {'mode': 'full'})
                    assert ready.wait(15)
                finally:
                    st_file.chmod(stat.S_IWRITE | stat.S_IREAD)
                try:
                    _, resp_b = _http_post(port, '/api/discovery/scan', {'mode': 'full'})
                    assert resp_b['ok'] is True and resp_b['errorCode'] == ''
                finally:
                    go.set()
                _, resp_a = fut_a.result()
                assert resp_a['ok'] is False, f'A wrongly inherited B success: {resp_a}'
                assert resp_a['scanSucceeded'] is False
                assert resp_a['errorCode'] == 'STATE_PERSIST_FAILED'
        finally:
            state.refresh_agent_icons = orig_refresh

        # Scenario 2: A succeeds, B fails (STATE_PERSIST_FAILED) before A returns HTTP response
        ready2, go2 = threading.Event(), threading.Event()

        def delay_first_ok(*a, **kw):
            res = orig_refresh(*a, **kw)
            if not ready2.is_set():
                ready2.set()
                assert go2.wait(20)
            return res

        state.refresh_agent_icons = delay_first_ok
        try:
            with ThreadPoolExecutor(1) as pool:
                fut_a2 = pool.submit(_http_post, port, '/api/discovery/scan', {'mode': 'full'})
                assert ready2.wait(15)
                st_file.chmod(stat.S_IREAD)
                try:
                    _, resp_b2 = _http_post(port, '/api/discovery/scan', {'mode': 'full'})
                    assert resp_b2['ok'] is False and resp_b2['errorCode'] == 'STATE_PERSIST_FAILED'
                finally:
                    st_file.chmod(stat.S_IWRITE | stat.S_IREAD)
                    go2.set()
                _, resp_a2 = fut_a2.result()
                assert resp_a2['ok'] is True, f'A wrongly inherited B failure: {resp_a2}'
                assert resp_a2['scanSucceeded'] is True
                assert resp_a2['errorCode'] == ''
        finally:
            state.refresh_agent_icons = orig_refresh
    finally:
        _stop_loopback_server(state, server, thread, sock)


# ============================================================================
# RC7-05: DSH static validation must reject missing core.asar / unresolved vars
# ============================================================================

def test_rc7_05_dsh_static_validation_requires_main_archive_and_resolved_deps(tmp_path: Path):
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

    with patch('subprocess.Popen', side_effect=AssertionError('must never launch CLI')):
        # 1) Missing core.asar -> MUST NOT be verified!
        cmd.write_text(head + args + '\r\n', encoding='utf-8')
        out_no_asar = validate_cli_candidate(cmd, dsh_def)
        assert out_no_asar.validation_status != 'verified', f'Missing core.asar wrongly verified: {out_no_asar}'

        # Create a spec-compliant Electron ASAR archive (16-byte Chromium Pickle header + payload)
        asar_path = root / 'cli' / 'dsh' / 'dependencies' / 'dsh' / 'core.asar'
        asar_path.parent.mkdir(parents=True, exist_ok=True)
        payload = b'console.log(1);'
        asar_header = json.dumps({'files': {'node_modules': {'files': {'@deepseek-ai': {'files': {'dsh': {'files': {'lib': {'files': {'bin.js': {'size': len(payload), 'offset': '0'}}}}}}}}}}}).encode('utf-8')
        pad = (-len(asar_header)) % 4
        header_payload_len = 4 + len(asar_header) + pad
        header_pickle_size = 4 + header_payload_len
        asar_path.write_bytes(
            struct.pack('<IIII', 4, header_pickle_size, header_payload_len, len(asar_header))
            + asar_header
            + (b'\x00' * pad)
            + payload
        )

        # 2) Valid layout with core.asar -> verified!
        out_ok = validate_cli_candidate(cmd, dsh_def)
        assert out_ok.ok and out_ok.validation_status == 'verified', f'Valid DSH with core.asar failed: {out_ok}'

        # 3) Unresolved variable in second --require -> MUST NOT be verified!
        cmd.write_text(head + args.replace(r'%ROOT%\cli\dsh\bin\console-hide.cjs', r'%RC7_UNSET%\console-hide.cjs') + '\r\n', encoding='utf-8')
        out_unset = validate_cli_candidate(cmd, dsh_def)
        assert out_unset.validation_status != 'verified', f'Unresolved var wrongly verified: {out_unset}'

        # 4) Cyclic variable in second --require -> MUST NOT be verified!
        cmd.write_text(
            head + 'set "RC7_X=%RC7_Y%"\r\nset "RC7_Y=%RC7_X%"\r\n'
            + args.replace(r'%ROOT%\cli\dsh\bin\console-hide.cjs', r'%RC7_X%\console-hide.cjs') + '\r\n',
            encoding='utf-8',
        )
        out_cycle = validate_cli_candidate(cmd, dsh_def)
        assert out_cycle.validation_status != 'verified', f'Cyclic var wrongly verified: {out_cycle}'


# ============================================================================
# RC7-06: Production stage_payload must enforce require_extras=True
# ============================================================================

def test_rc7_06_production_stage_payload_enforces_require_extras():
    import inspect
    import tools.build_installer as bi

    src = inspect.getsource(bi.stage_payload)
    assert 'require_extras=True' in src, 'stage_payload must pass require_extras=True to collect_payload_files in production'
