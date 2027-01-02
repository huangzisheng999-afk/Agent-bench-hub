"""Stage A (v1.2.3) regression tests for F1 (model switch window), F2 (scoped cache/revocation),
F3 (Demo strict offline + Live/Installed 1x auto-update check & download icon), F4 (hot config),
and A06 (release tag, provenance, and dynamic runtime inventory gates).
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent
APP = ROOT / 'app'
for p in (str(ROOT), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)

import backend_server as BS
import bench_core as BC
import context_window_store as CWS
import installer_support
import live_agents as LA
from version import APP_VERSION, RELEASE_REPO


# ===========================================================================
# F1 / A02: Switching model or endpoint must never inherit old context window
# ===========================================================================

def test_f1_model_switch_drops_inherited_endpoint_window(monkeypatch):
    monkeypatch.setattr(BC, '_catalog_entry', lambda _model: {})

    base = {
        'agent': 'codex',
        'configured_model': 'synth-A',
        'endpoint': 'http://127.0.0.1:19091/a/v1',
        'context_window': 64000,
        'context_window_source': 'endpoint',
    }

    # 1) Model A (64k/endpoint) -> Model B (no catalog, no log window, 16k input)
    live_b_unknown = {
        'agent': 'codex',
        'running': True,
        'model': 'synth-B',
        'last_input_tokens': 16000,
        'context_window': None,
        'context_window_source': 'unknown',
    }
    res_b = BC.resolve_agent_model_state(base, {'agents': [live_b_unknown]})
    assert res_b['active_model'] == 'synth-B'
    assert res_b['context_window'] is None
    assert res_b['context_window_source'] == 'unknown'
    assert res_b['context_ratio'] is None
    assert res_b['last_input_tokens'] == 16000

    # 2) Control: Model B explicitly reports 128000 in log -> 128000 / log / 12.5%
    live_b_explicit = {
        'agent': 'codex',
        'running': True,
        'model': 'synth-B',
        'last_input_tokens': 16000,
        'context_window': 128000,
        'context_window_source': 'log',
    }
    res_b_log = BC.resolve_agent_model_state(base, {'agents': [live_b_explicit]})
    assert res_b_log['context_window'] == 128000
    assert res_b_log['context_window_source'] == 'log'
    assert res_b_log['context_ratio'] == pytest.approx(0.125, rel=1e-6)
    assert res_b_log['last_input_tokens'] == 16000

    # 3) Control: Model A unchanged -> keeps 64000 / endpoint / 25%
    live_a_same = {
        'agent': 'codex',
        'running': True,
        'model': 'synth-A',
        'last_input_tokens': 16000,
        'context_window': None,
        'context_window_source': 'unknown',
    }
    res_a = BC.resolve_agent_model_state(base, {'agents': [live_a_same]})
    assert res_a['context_window'] == 64000
    assert res_a['context_window_source'] == 'endpoint'
    assert res_a['context_ratio'] == pytest.approx(0.25, rel=1e-6)
    assert res_a['last_input_tokens'] == 16000


def test_f1_same_model_endpoint_switch_drops_old_endpoint_window(monkeypatch):
    monkeypatch.setattr(BC, '_catalog_entry', lambda _model: {})
    store = CWS.ContextWindowStore(':memory:')
    store.record_endpoint_models('http://127.0.0.1:19091/a/v1', {'synth-A': {'contextWindow': 64000}})

    base = {
        'agent': 'codex',
        'configured_model': 'synth-A',
        'endpoint': 'http://127.0.0.1:19091/a/v1',
        'context_window': 64000,
        'context_window_source': 'endpoint',
    }
    live_other_ep = {
        'agent': 'codex',
        'running': True,
        'model': 'synth-A',
        'last_input_tokens': 16000,
        'context_window': None,
        'context_window_source': 'unknown',
        'live_params': {'endpoint': 'http://127.0.0.1:19091/b/v1'},
    }
    res = BC.resolve_agent_model_state(base, {'agents': [live_other_ep]}, ctx_store=store)
    assert res['context_window'] is None
    assert res['context_window_source'] == 'unknown'
    assert res['context_ratio'] is None
    assert res['last_input_tokens'] == 16000

    # When /b/v1 actually declares 128k in store, same-model endpoint switch picks /b/v1's 128k
    store.record_endpoint_models('http://127.0.0.1:19091/b/v1', {'synth-A': {'contextWindow': 128000}})
    res_b = BC.resolve_agent_model_state(base, {'agents': [live_other_ep]}, ctx_store=store)
    assert res_b['context_window'] == 128000
    assert res_b['context_window_source'] == 'endpoint'
    assert res_b['context_ratio'] == pytest.approx(0.125, rel=1e-6)


def test_f1_active_run_and_stale_ratio_and_explicit_log_switch(tmp_path, monkeypatch):
    monkeypatch.setattr(BC, '_catalog_entry', lambda _model: {})

    # 1) Active Bench run switching model drops old config window
    base = {
        'agent': 'codex',
        'configured_model': 'synth-A',
        'context_window': 64000,
        'context_window_source': 'config',
        'max_output_tokens': 8192,
    }
    active_run = {
        'agent': 'codex',
        'status': 'running',
        'requests': [{'request_model': 'synth-B', 'response_model': 'synth-B'}],
    }
    res_run = BC.resolve_agent_model_state(base, active_run=active_run)
    assert res_run['active_model'] == 'synth-B'
    assert res_run['context_window'] is None
    assert res_run['context_window_source'] == 'unknown'
    assert res_run['context_ratio'] is None

    # 2) Stale live context_ratio must never survive when resolved context_window is None
    live_stale_ratio = {
        'agent': 'codex',
        'running': True,
        'model': 'synth-B',
        'last_input_tokens': 16000,
        'context_window': None,
        'context_window_source': 'unknown',
        'context_ratio': 0.25,
    }
    res_stale = BC.resolve_agent_model_state(base, {'agents': [live_stale_ratio]})
    assert res_stale['context_window'] is None
    assert res_stale['context_ratio'] is None
    assert res_stale['last_input_tokens'] == 16000

    # 3) SessionState explicit log context window must clear when switching models mid-session
    cx_root = tmp_path / 'codex'
    cx_ad = LA.Adapter('codex', 'Codex', ('codex.exe',), '.codex', root=cx_root)
    cx_file = cx_root / 'sessions' / '2027' / '01' / '01' / 'rollout-switch.jsonl'
    cx_file.parent.mkdir(parents=True)
    now_s = time.time()
    turn1 = [
        {'type': 'turn_context', 'timestamp': now_s - 20, 'payload': {'model': 'synth-A'}},
        {'type': 'event_msg', 'timestamp': now_s - 15, 'payload': {
            'type': 'token_count',
            'info': {
                'model_context_window': 64000,
                'last_token_usage': {'input_tokens': 16000, 'output_tokens': 100},
            },
        }},
    ]
    cx_file.write_text('\n'.join(json.dumps(e) for e in turn1) + '\n', encoding='utf-8')
    st = LA.SessionState(cx_ad, cx_file, 'proj', 'r-switch')
    st.read_new()
    snap1 = st.snapshot(now_s, running=True)
    assert snap1['model'] == 'synth-A'
    assert snap1['context_window'] == 64000
    assert snap1['context_window_source'] == 'log'
    assert snap1['context_ratio'] == pytest.approx(0.25, rel=1e-6)

    # Switch to synth-B without an explicit model_context_window in log
    turn2 = [
        {'type': 'turn_context', 'timestamp': now_s - 5, 'payload': {'model': 'synth-B'}},
        {'type': 'event_msg', 'timestamp': now_s - 2, 'payload': {
            'type': 'token_count',
            'info': {
                'last_token_usage': {'input_tokens': 16000, 'output_tokens': 120},
            },
        }},
    ]
    with cx_file.open('a', encoding='utf-8') as fh:
        fh.write('\n'.join(json.dumps(e) for e in turn2) + '\n')
    st.read_new()
    snap2 = st.snapshot(now_s, running=True)
    assert snap2['model'] == 'synth-B'
    assert snap2['context_window'] is None
    assert snap2['context_window_source'] == 'unknown'
    assert snap2['context_ratio'] is None
    assert snap2['last_input_tokens'] == 16000


def test_f1_idle_to_active_and_uncertain_alias_not_merged(monkeypatch):
    monkeypatch.setattr(BC, '_catalog_entry', lambda _model: {})

    # Uncertain aliases / distinct tags must NOT be merged
    assert BC._same_model_identity('qwen3:14b', 'qwen3:32b', 'ollama') is False
    assert BC._same_model_identity('llama3:8b', 'qwen3:8b', 'ollama') is False
    assert BC._same_model_identity('provA/model-x', 'provB/model-x', 'codex') is False
    assert BC._same_model_identity('qwen3:latest', 'qwen3', 'ollama') is True

    # Idle process -> active session on different model -> stopped: never leaks old window
    base = {
        'agent': 'ollama',
        'configured_model': 'qwen3:14b',
        'context_window': 64000,
        'context_window_source': 'endpoint',
    }
    idle_snap = {'sources': [{'key': 'ollama', 'running': True, 'main_pid': 42}], 'agents': []}
    res_idle = BC.resolve_agent_model_state(base, idle_snap)
    assert res_idle['runtime_state'] == 'idle_process'
    assert res_idle['context_window'] == 64000
    assert res_idle['context_ratio'] is None

    active_other_tag = {
        'sources': [{'key': 'ollama', 'running': True, 'main_pid': 42}],
        'agents': [{
            'agent': 'ollama', 'running': True, 'model': 'qwen3:32b',
            'last_input_tokens': 16000, 'context_window': None, 'context_window_source': 'unknown',
        }],
    }
    res_active = BC.resolve_agent_model_state(base, active_other_tag)
    assert res_active['active_model'] == 'qwen3:32b'
    assert res_active['context_window'] is None
    assert res_active['context_window_source'] == 'unknown'
    assert res_active['context_ratio'] is None
    assert res_active['last_input_tokens'] == 16000


def test_f1_frontend_model_card_and_monitor_unknown_window_display():
    app_js = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
    # Ensure distinct labels for config, catalog/endpoint, explicit log, and inferred sources
    for marker in ('配置值', '目录声明', '日志实报', '推断值', '未知 · 已用'):
        assert marker in app_js
    assert "tok.context_window ? fmtInt(tok.context_window) : '未知'" in app_js
    assert 'Boolean(tok.context_window) && tok.context_ratio != null' in app_js


# ===========================================================================
# F2 / A03: Scoped monitor window cache, revocation, ordering & safety
# ===========================================================================

def test_f2_same_host_different_path_revocation_and_third_port():
    db = CWS.ContextWindowStore(':memory:')
    a = 'http://127.0.0.1:19091/a/v1'
    b = 'http://127.0.0.1:19091/b/v1'
    c = 'http://127.0.0.1:19092/a/v1'
    m = 'synth-tag'

    db.record_endpoint_models(a, {m: {'contextWindow': 64000}})
    assert db.lookup_endpoint_window(m, a)[0] == 64000
    assert db.lookup_endpoint_window(m, b)[0] is None
    assert db.lookup_endpoint_window(m, c)[0] is None

    db.record_endpoint_models(b, {m: {'contextWindow': 128000}})
    assert db.lookup_endpoint_window(m, a)[0] == 64000
    assert db.lookup_endpoint_window(m, b)[0] == 128000
    assert db.lookup_endpoint_window(m, c)[0] is None

    # Empty successful directory for B revokes B only; A stays 64k
    db.record_endpoint_models(b, {})
    assert db.lookup_endpoint_window(m, b)[0] is None
    assert db.lookup_endpoint_window(m, a)[0] == 64000


def test_f2_scope_dimensions_out_of_order_failure_legacy_and_cold_restart(tmp_path):
    db_path = tmp_path / 'ctx-store.sqlite3'
    db = CWS.ContextWindowStore(db_path)
    ep = 'http://127.0.0.1:19091/shared/v1'
    m = 'synth-tag'

    # Protocol, provider+revision, and account isolation
    db.record_endpoint_models(ep, {m: {'contextWindow': 64000}}, protocol='openai', provider_id='prov1', provider_revision='rev1', account_id='user-a@private.example')
    db.record_endpoint_models(ep, {m: {'contextWindow': 128000}}, protocol='anthropic', provider_id='prov1', provider_revision='rev1', account_id='user-a@private.example')
    db.record_endpoint_models(ep, {m: {'contextWindow': 256000}}, protocol='openai', provider_id='prov1', provider_revision='rev2', account_id='user-a@private.example')
    db.record_endpoint_models(ep, {m: {'contextWindow': 512000}}, protocol='openai', provider_id='prov1', provider_revision='rev1', account_id='user-b@private.example')

    assert db.lookup_endpoint_window(m, ep, protocol='openai', provider_id='prov1', provider_revision='rev1', account_id='user-a@private.example')[0] == 64000
    assert db.lookup_endpoint_window(m, ep, protocol='anthropic', provider_id='prov1', provider_revision='rev1', account_id='user-a@private.example')[0] == 128000
    assert db.lookup_endpoint_window(m, ep, protocol='openai', provider_id='prov1', provider_revision='rev2', account_id='user-a@private.example')[0] == 256000
    assert db.lookup_endpoint_window(m, ep, protocol='openai', provider_id='prov1', provider_revision='rev1', account_id='user-b@private.example')[0] == 512000
    # Unscoped lookup across conflicting scopes at the same URL must never guess
    assert db.lookup_endpoint_window(m, ep)[0] is None

    # Hand-entered secret channel or private query URL -> session-only, NEVER persisted in SQLite
    secret_key = 'sk-super-secret-manual-token-99999'
    secret_query = 'secret_tok_88888'
    ep_manual = f'http://127.0.0.1:19091/manual/v1?api_key={secret_query}'
    db.record_endpoint_models(ep_manual, {m: {'contextWindow': 96000}}, api_key=secret_key)
    assert db.lookup_endpoint_window(m, ep_manual, api_key=secret_key)[0] == 96000
    assert db.lookup_endpoint_window(m, ep_manual, api_key='sk-different-key')[0] is None

    # Out-of-order refresh protection
    ep_ord = 'http://127.0.0.1:19091/order/v1'
    g1 = db.begin_endpoint_refresh(ep_ord)
    g2 = db.begin_endpoint_refresh(ep_ord)
    assert g2 > g1
    db.record_endpoint_models(ep_ord, {m: {'contextWindow': 128000}}, generation=g2)
    db.record_endpoint_models(ep_ord, {m: {'contextWindow': 64000}}, generation=g1)
    assert db.lookup_endpoint_window(m, ep_ord)[0] == 128000

    # Request failure degrades to unknown / stale_unverified instead of pretending current
    ep_fail = 'http://127.0.0.1:19091/fail/v1'
    db.record_endpoint_models(ep_fail, {m: {'contextWindow': 64000}})
    assert db.lookup_endpoint_window(m, ep_fail)[0] == 64000
    db.record_endpoint_failure(ep_fail, reason='timeout')
    assert db.lookup_endpoint_window(m, ep_fail)[0] is None
    win, src, meta = db.resolve_stored('codex', m, endpoint_url=ep_fail)
    assert win is None and src == 'unknown'
    assert meta.get('endpointStatus') == 'stale_failed'
    assert meta.get('endpointStaleWindow') == 64000

    # Legacy host-only row in endpoint_model_catalog must NOT auto-promote
    ep_legacy = 'http://127.0.0.1:19099/legacy/v1'
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            'INSERT OR REPLACE INTO endpoint_model_catalog '
            '(endpoint_host, model_key, raw_model, context_window, max_output_tokens, updated_at) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            ('http://127.0.0.1:19099', m, m, 32000, 4096, time.time()),
        )
    assert db.lookup_endpoint_window(m, ep_legacy)[0] is None

    # Inspect raw SQLite bytes: zero raw secrets, private query params, or raw accounts persisted
    raw_bytes = db_path.read_bytes()
    for forbidden in (secret_key.encode(), secret_query.encode(), b'user-a@private.example', b'user-b@private.example'):
        assert forbidden not in raw_bytes

    # Cold restart consistency: persistent scopes survive; session-only secret scope does not
    db2 = CWS.ContextWindowStore(db_path)
    assert db2.lookup_endpoint_window(m, ep_ord)[0] == 128000
    assert db2.lookup_endpoint_window(m, ep_fail)[0] is None
    assert db2.lookup_endpoint_window(m, ep_manual, api_key=secret_key)[0] is None


def test_f2_backend_models_endpoint_revokes_on_empty_success(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', '')
    monkeypatch.setattr(BC, 'APP_HOME', tmp_path / 'bench-home')

    mode = {'b_empty': False}

    class FakeDualPathModels(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == '/a/v1/models':
                data = [{'id': 'synth-tag', 'context_length': 64000}]
            elif self.path == '/b/v1/models':
                data = [] if mode['b_empty'] else [{'id': 'synth-tag', 'context_length': 128000}]
            else:
                self.send_error(404)
                return
            body = json.dumps({'data': data}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(('127.0.0.1', 0), FakeDualPathModels)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state = BS.BenchBackendState(use_live_host=False, installed=True, auto_weather=False, allow_geo_sync=False)
    try:
        client = TestClient(BS.create_app(state))
        ep_a = f'http://127.0.0.1:{server.server_port}/a/v1'
        ep_b = f'http://127.0.0.1:{server.server_port}/b/v1'

        r_a = client.post('/api/fingerprint/models', headers={'X-Bench-Fingerprint': '1'},
                          json={'protocol': 'openai', 'endpoint': ep_a, 'apiKey': ''})
        assert r_a.status_code == 200
        assert state.ctx_store.lookup_endpoint_window('synth-tag', ep_a)[0] == 64000
        assert state.ctx_store.lookup_endpoint_window('synth-tag', ep_b)[0] is None

        r_b1 = client.post('/api/fingerprint/models', headers={'X-Bench-Fingerprint': '1'},
                           json={'protocol': 'openai', 'endpoint': ep_b, 'apiKey': ''})
        assert r_b1.status_code == 200
        assert state.ctx_store.lookup_endpoint_window('synth-tag', ep_b)[0] == 128000
        assert state.ctx_store.lookup_endpoint_window('synth-tag', ep_a)[0] == 64000

        mode['b_empty'] = True
        r_b2 = client.post('/api/fingerprint/models', headers={'X-Bench-Fingerprint': '1'},
                           json={'protocol': 'openai', 'endpoint': ep_b, 'apiKey': ''})
        assert r_b2.status_code == 200
        assert r_b2.json()['models'] == []
        assert state.ctx_store.lookup_endpoint_window('synth-tag', ep_b)[0] is None
        assert state.ctx_store.lookup_endpoint_window('synth-tag', ep_a)[0] == 64000
    finally:
        state.stop()
        server.shutdown()
        server.server_close()


# ===========================================================================
# F3 / A04: Demo/Capture/Smoke strict offline + Live/Installed 1x auto-check
# ===========================================================================

@pytest.mark.parametrize('mode_kwargs', [
    {'use_live_host': False, 'installed': False, 'is_capture': False, 'is_smoke': False},
    {'use_live_host': False, 'installed': False, 'is_capture': True, 'is_smoke': False},
    {'use_live_host': True, 'installed': False, 'is_capture': False, 'is_smoke': True},
    {'use_live_host': True, 'installed': True, 'is_capture': False, 'is_smoke': True},
    {'use_live_host': False, 'installed': True, 'is_capture': False, 'is_smoke': False},
])
def test_f3_backend_offline_modes_block_update_check_with_zero_outbound(monkeypatch, tmp_path, mode_kwargs):
    import urllib.request as _urlreq

    installer_support.clear_update_cache()
    outbound = {'fetch_release': 0, 'urlopen': 0}

    def counting_release(*args, **kwargs):
        outbound['fetch_release'] += 1
        raise AssertionError('Outbound update check must never execute in offline mode')

    def counting_urlopen(req, *args, **kwargs):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        if not url.startswith(('http://127.0.0.1', 'http://localhost')):
            outbound['urlopen'] += 1
            raise AssertionError(f'Unexpected outbound transport in offline mode: {url}')
        raise RuntimeError('blocked in test')

    monkeypatch.setattr(installer_support, '_fetch_latest_release', counting_release)
    monkeypatch.setattr(_urlreq, 'urlopen', counting_urlopen)
    monkeypatch.setattr(BC, 'APP_HOME', tmp_path / 'offline-home')

    state = BS.BenchBackendState(auto_weather=False, allow_geo_sync=False, **mode_kwargs)
    try:
        with TestClient(BS.create_app(state)) as client:
            boot = client.get('/api/bootstrap').json()
            assert boot.get('allowUpdateCheck') is False
            assert boot.get('allowAutoUpdateCheck') is False

            r1 = client.get('/api/update/check')
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1['ok'] is False
            assert d1['hasUpdate'] is False
            assert d1.get('offline') is True

            r2 = client.get('/api/update/check?force=1')
            assert r2.status_code == 200
            assert r2.json()['ok'] is False
            assert outbound == {'fetch_release': 0, 'urlopen': 0}
    finally:
        installer_support.clear_update_cache()
        state.stop()


@pytest.mark.parametrize('mode_kwargs', [
    {'use_live_host': False, 'installed': False, 'is_capture': False, 'is_smoke': False},
    {'use_live_host': False, 'installed': False, 'is_capture': True, 'is_smoke': False},
    {'use_live_host': True, 'installed': False, 'is_capture': False, 'is_smoke': True},
    {'use_live_host': True, 'installed': True, 'is_capture': False, 'is_smoke': True},
    {'use_live_host': False, 'installed': True, 'is_capture': False, 'is_smoke': False},
])
def test_f3_backend_offline_modes_block_open_installer_release(monkeypatch, tmp_path, mode_kwargs):
    calls = {'open_release_page': 0, 'webbrowser_open': 0}

    def forbidden_open_release_page(*args, **kwargs):
        calls['open_release_page'] += 1
        raise AssertionError('open_release_page must never execute in offline mode')

    def forbidden_webbrowser_open(*args, **kwargs):
        calls['webbrowser_open'] += 1
        raise AssertionError('webbrowser.open must never execute in offline mode')

    monkeypatch.setattr(installer_support, 'open_release_page', forbidden_open_release_page)
    monkeypatch.setattr(installer_support.webbrowser, 'open', forbidden_webbrowser_open)
    monkeypatch.setattr(BC, 'APP_HOME', tmp_path / 'offline-open-home')

    exe_url = f'https://github.com/{RELEASE_REPO}/releases/download/v9.9.9/AgentBench-Setup-9.9.9-win-x64.exe'
    state = BS.BenchBackendState(auto_weather=False, allow_geo_sync=False, **mode_kwargs)
    try:
        with TestClient(BS.create_app(state)) as client:
            for req_kwargs in ({}, {'json': {'url': exe_url}}):
                resp = client.post('/api/action/open-installer-release', **req_kwargs)
                assert resp.status_code == 403
                data = resp.json()
                assert data['ok'] is False
                assert data['offline'] is True
                assert data['blocked'] is True
                assert data.get('error')
            assert calls == {'open_release_page': 0, 'webbrowser_open': 0}
    finally:
        state.stop()


@pytest.mark.parametrize('installed', [False, True])
def test_f3_backend_live_and_installed_allow_update_check_via_stub(monkeypatch, tmp_path, installed):
    import agent_registry as AR

    installer_support.clear_update_cache()
    calls = {'count': 0}
    exe_url = f'https://github.com/{RELEASE_REPO}/releases/download/v9.9.9/AgentBench-Setup-9.9.9-win-x64.exe'

    def fake_fetch(timeout=8.0, current_version=APP_VERSION):
        calls['count'] += 1
        return {
            'tag_name': 'v9.9.9',
            'html_url': f'https://github.com/{RELEASE_REPO}/releases/tag/v9.9.9',
            'assets': [{'name': 'AgentBench-Setup-9.9.9-win-x64.exe', 'browser_download_url': exe_url}],
        }

    class _StubLive:
        def __init__(self, *, adapters, on_refresh):
            self._snap = {'generated_at': time.time(), 'sources': [], 'agents': [], 'events': [], 'totals': {}}
        def set_ctx_store(self, _store): pass
        def sync_adapters(self, _adapters): pass
        def start(self): pass
        def stop(self): pass
        def refresh_once(self): pass
        def snapshot(self): return self._snap

    monkeypatch.setattr(installer_support, '_fetch_latest_release', fake_fetch)
    monkeypatch.setattr(AR, 'refresh_registry', lambda scan_host=True, **kw: {})
    monkeypatch.setattr(LA, 'LiveAgentService', _StubLive)

    state = BS.BenchBackendState(
        use_live_host=True,
        installed=installed,
        is_capture=False,
        is_smoke=False,
        auto_weather=False,
        allow_geo_sync=False,
        live_home=tmp_path / ('inst' if installed else 'live'),
    )
    try:
        with TestClient(BS.create_app(state)) as client:
            boot = client.get('/api/bootstrap').json()
            assert boot['allowUpdateCheck'] is True
            assert boot['allowAutoUpdateCheck'] is True
            res = client.get('/api/update/check').json()
            assert res['ok'] is True
            assert res['hasUpdate'] is True
            assert res['latestVersion'] == '9.9.9'
            assert res['downloadUrl'] == exe_url
            assert calls['count'] == 1
    finally:
        installer_support.clear_update_cache()
        state.stop()


def test_f3_frontend_demo_zero_requests_and_live_single_auto_check():
    """Run web/app.js in a minimal Node DOM/timer harness to verify startup update scheduling."""
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const appSrc = fs.readFileSync('web/app.js', 'utf8');

function runScenario(mode, updateResp) {
  const fetches = [];
  const timers = [];
  const toasts = [];
  let now = 0;

  function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
      add: (...xs) => xs.forEach(x => set.add(x)),
      remove: (...xs) => xs.forEach(x => set.delete(x)),
      toggle: (x, force) => { const on = force === undefined ? !set.has(x) : Boolean(force); if (on) set.add(x); else set.delete(x); return on; },
      contains: (x) => set.has(x),
      toArray: () => [...set],
    };
  }

  function makeEl(id = '', cls = []) {
    const attrs = {};
    const listeners = {};
    let _parent = null;
    const el = {
      id,
      classList: makeClassList(cls),
      style: { setProperty: () => {}, removeProperty: () => {} },
      dataset: {},
      children: [],
      rows: [],
      textContent: '',
      innerHTML: '',
      value: '',
      disabled: false,
      title: '',
      href: '',
      tabIndex: 0,
      inert: false,
      offsetWidth: 100,
      offsetHeight: 32,
      clientWidth: 100,
      clientHeight: 32,
      width: 100,
      height: 32,
      setAttribute: (k, v) => { attrs[k] = String(v); },
      getAttribute: (k) => attrs[k] ?? null,
      removeAttribute: (k) => { delete attrs[k]; },
      toggleAttribute: (k, force) => { const on = force === undefined ? !(k in attrs) : Boolean(force); if (on) attrs[k] = ''; else delete attrs[k]; return on; },
      hasAttribute: (k) => k in attrs,
      addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
      removeEventListener: () => {},
      dispatchEvent: () => true,
      click: () => {
        if (typeof el.onclick === 'function') el.onclick({ target: el, preventDefault: () => {} });
        for (const fn of (listeners.click || [])) fn({ target: el, preventDefault: () => {} });
      },
      focus: () => {},
      blur: () => {},
      animate: () => ({ cancel: () => {}, finished: Promise.resolve() }),
      getBoundingClientRect: () => ({ top: 0, left: 0, width: 100, height: 32, right: 100, bottom: 32 }),
      querySelector: () => makeEl(),
      querySelectorAll: () => [],
      closest: () => null,
      contains: () => false,
      matches: () => false,
      appendChild: (c) => c,
      replaceChildren: () => {},
      insertAdjacentHTML: () => {},
      get parentElement() { return _parent || (_parent = { title: '', style: { setProperty: () => {} }, classList: makeClassList(), querySelector: () => makeEl(), querySelectorAll: () => [], getBoundingClientRect: () => ({ top: 0, left: 0, width: 100, height: 32 }) }); },
      getContext: () => ({
        clearRect: () => {}, save: () => {}, restore: () => {}, beginPath: () => {},
        arc: () => {}, stroke: () => {}, fill: () => {}, moveTo: () => {}, lineTo: () => {},
        fillText: () => {}, measureText: () => ({ width: 10 }), scale: () => {},
        createLinearGradient: () => ({ addColorStop: () => {} }),
        createRadialGradient: () => ({ addColorStop: () => {} }),
      }),
    };
    return el;
  }

  const elements = new Map();
  function getEl(id) {
    if (!elements.has(id)) {
      const initCls = (id === 'btn-update-download' || id === 'installer-fallback-link') ? ['hidden'] : [];
      elements.set(id, makeEl(id, initCls));
    }
    return elements.get(id);
  }

  // Pre-seed critical elements
  ['btn-installer', 'btn-update-download', 'installer-fallback-link', 'toast-bar'].forEach(getEl);
  // Observe toast messages via toast-bar element textContent setter
  const toastEl = getEl('toast-bar');
  let _toastText = '';
  Object.defineProperty(toastEl, 'textContent', {
    get: () => _toastText,
    set: (v) => { _toastText = String(v); if (_toastText) toasts.push(_toastText); },
  });

  const bootPayload = {
    season: 'winter',
    weather: 'snowy',
    installed: mode === 'installed',
    useLiveHost: mode === 'live' || mode === 'installed',
    isCapture: mode === 'capture',
    isSmoke: mode === 'smoke',
    allowUpdateCheck: mode === 'live' || mode === 'installed',
    allowAutoUpdateCheck: mode === 'live' || mode === 'installed',
    autoWeather: false,
    allowGeoSync: false,
    geoSyncing: false,
    geoSnapshot: null,
    geoSummary: '',
    refreshing: false,
    cloudVariant: 'c',
    rainIntensity: 'moderate',
    snowChristmas: true,
    seasons: [{ key: 'winter', name: '冬', short: '冬', swatches: ['#fff','#fff','#000','#000','#000'], accent: '#000' }],
    weathers: [{ key: 'snowy', title: '瑞雪 · 晴雪', summary: '', icon: '', accent: '#000' }],
    themes: { winter: { snowy: { bg:'#fff', ink:'#000', surface:'#fff', muted:'#666', border:'#ddd', sidebar:'#eee', primary:'#111', primarySubtle:'#eee', accent:'#111', accentText:'#fff', sourceSelectedBorder:'#111' } } },
    instruments: { styles: {} },
    logoAgents: [],
    agentIcons: {},
    monitor: { view: null, sources: [], sessions: [], source: 'auto', refreshClock: '12:00:00' },
    agentMonitor: { scope: 'desktop:all', range: '24h', scopeOptions: [], rangeOptions: [], statusOptions: [], overview: {}, rows: [], connection: { text: '', tone: 'muted', live: false } },
    models: { cards: [], summary: {} },
    fingerprint: {},
  };

  const sandbox = {
    console,
    Math, Date, Number, String, Boolean, Array, Object, Set, Map, JSON, RegExp, Error, Promise,
    encodeURIComponent, decodeURIComponent, parseInt, parseFloat, isNaN, isFinite,
    AbortSignal: { timeout: () => ({}) },
    performance: { now: () => now },
    setTimeout: (fn, ms = 0) => {
      const id = timers.length + 1;
      timers.push({ id, fn, at: now + ms, fired: false, cancelled: false });
      return id;
    },
    clearTimeout: (id) => { const t = timers.find(x => x.id === id); if (t) t.cancelled = true; },
    setInterval: () => 0,
    clearInterval: () => {},
    requestAnimationFrame: () => 0,
    cancelAnimationFrame: () => {},
    IntersectionObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} disconnect() {} },
    WebSocket: class {
      constructor() { this.readyState = 1; }
      addEventListener() {}
      send() {}
      close() {}
    },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    fetch: async (url, opts = {}) => {
      fetches.push({ url: String(url), method: (opts && opts.method) || 'GET', body: opts && opts.body });
      if (String(url).startsWith('/api/bootstrap')) {
        return { ok: true, status: 200, json: async () => bootPayload };
      }
      if (String(url).startsWith('/api/update/check')) {
        if (updateResp && updateResp.__throw) throw new Error('network down');
        return { ok: true, status: 200, json: async () => updateResp };
      }
      if (String(url).startsWith('/api/action/open-installer-release')) {
        const failOpen = updateResp && updateResp.__failOpen;
        return {
          ok: !failOpen,
          status: failOpen ? 502 : 200,
          json: async () => (failOpen
            ? { ok: false, error: '无法打开浏览器', downloadUrl: updateResp.downloadUrl, url: updateResp.downloadUrl }
            : { ok: true, url: updateResp.downloadUrl }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    },
    location: { protocol: 'http:', host: '127.0.0.1:8000', reload: () => {} },
    matchMedia: () => ({ matches: true, addEventListener: () => {} }),
    document: {
      documentElement: makeEl('html'),
      body: makeEl('body'),
      hidden: false,
      getElementById: getEl,
      querySelector: () => makeEl(),
      querySelectorAll: () => [],
      addEventListener: () => {},
      createElement: () => makeEl(),
    },
    window: null,
  };
  sandbox.window = sandbox;
  sandbox.window.BenchGauges = {
    WeatherDial: class { setData() {} resize() {} setTheme() {} setWeather() {} setInstrument() {} draw() {} },
    niceSpeedMax: () => 200,
    drawSparkline: () => {},
    drawStartupRing: () => {},
  };
  sandbox.window.BenchFingerprint = { bind: () => {}, render: () => {} };
  sandbox.window.BenchIcons = { update: () => false, html: () => '' };
  sandbox.window.BenchSelect = { refresh: () => {} };
  sandbox.window.BenchInstruments = { apply: () => {}, resolve: () => null };
  sandbox.window.BenchRain = null;
  sandbox.window.BenchSnow = { christmasTheme: (t) => t };
  sandbox.window.addEventListener = () => {};
  sandbox.window.dispatchEvent = () => true;
  sandbox.window.getComputedStyle = () => ({ getPropertyValue: () => '' });
  sandbox.document.fonts = { ready: Promise.resolve() };

  vm.runInNewContext(appSrc, sandbox, { filename: 'web/app.js' });

  async function flushMicrotasks(n = 12) {
    for (let i = 0; i < n; i++) await Promise.resolve();
  }

  async function advance(ms) {
    const target = now + ms;
    while (true) {
      await flushMicrotasks();
      const due = timers.filter(t => !t.fired && !t.cancelled && t.at <= target).sort((a, b) => a.at - b.at);
      if (!due.length) break;
      const t = due[0];
      now = t.at;
      t.fired = true;
      t.fn();
      await flushMicrotasks();
    }
    now = target;
    await flushMicrotasks();
  }

  return {
    advance,
    flushMicrotasks,
    fetches,
    toasts,
    getEl,
  };
}

(async () => {
  const results = {};

  // 1) Demo mode: wait 2500ms + manual click -> 0 /api/update/check calls, icon hidden, guidance toast shown
  const demo = runScenario('demo', { ok: true, hasUpdate: true, latestVersion: '9.9.9' });
  await demo.advance(2500);
  const demoAutoCalls = demo.fetches.filter(f => f.url.startsWith('/api/update/check')).length;
  demo.getEl('btn-installer').click();
  await demo.flushMicrotasks();
  const demoTotalCalls = demo.fetches.filter(f => f.url.startsWith('/api/update/check')).length;
  results.demo = {
    autoCalls: demoAutoCalls,
    totalCalls: demoTotalCalls,
    dlHidden: demo.getEl('btn-update-download').classList.contains('hidden'),
    toasts: demo.toasts,
  };

  // 2) Live mode with update available -> 1 silent startup call, icon visible with version, download + manual force=1 + fallback works
  const updUrl = 'https://github.com/huangzisheng999-afk/Agent-bench-hub/releases/download/v9.9.9/AgentBench-Setup-9.9.9-win-x64.exe';
  const liveUpd = runScenario('live', {
    ok: true, hasUpdate: true, currentVersion: '1.2.3', latestVersion: '9.9.9',
    assetName: 'AgentBench-Setup-9.9.9-win-x64.exe', downloadUrl: updUrl, releaseUrl: updUrl, directInstaller: true,
  });
  await liveUpd.advance(2500);
  const liveAutoCalls = liveUpd.fetches.filter(f => f.url.startsWith('/api/update/check')).length;
  const liveAutoToasts = [...liveUpd.toasts];
  const dlBtn = liveUpd.getEl('btn-update-download');
  const liveDlVisible = !dlBtn.classList.contains('hidden');
  const liveDlTitle = dlBtn.title;
  const liveDlAria = dlBtn.getAttribute('aria-label');
  dlBtn.click();
  await liveUpd.flushMicrotasks();
  const openCalls = liveUpd.fetches.filter(f => f.url === '/api/action/open-installer-release');
  liveUpd.getEl('btn-installer').click();
  await liveUpd.flushMicrotasks();
  const manualForceCalls = liveUpd.fetches.filter(f => f.url === '/api/update/check?force=1').length;
  results.liveUpdate = {
    autoCalls: liveAutoCalls,
    autoToasts: liveAutoToasts,
    dlVisible: liveDlVisible,
    dlTitle: liveDlTitle,
    dlAria: liveDlAria,
    openCallCount: openCalls.length,
    openBody: openCalls[0]?.body || '',
    manualForceCalls,
    totalToasts: liveUpd.toasts,
  };

  // 2b) Live mode download fallback link shown when browser open returns 502
  const liveFailOpen = runScenario('live', {
    ok: true, hasUpdate: true, currentVersion: '1.2.3', latestVersion: '9.9.9',
    assetName: 'AgentBench-Setup-9.9.9-win-x64.exe', downloadUrl: updUrl, releaseUrl: updUrl, directInstaller: true,
    __failOpen: true,
  });
  await liveFailOpen.advance(2500);
  liveFailOpen.getEl('btn-update-download').click();
  await liveFailOpen.flushMicrotasks();
  results.liveFallback = {
    fallbackHidden: liveFailOpen.getEl('installer-fallback-link').classList.contains('hidden'),
    fallbackHref: liveFailOpen.getEl('installer-fallback-link').href,
  };

  // 2c) Capture & Smoke modes: 0 update-check calls
  const cap = runScenario('capture', { ok: true, hasUpdate: true, latestVersion: '9.9.9' });
  await cap.advance(2500);
  const smk = runScenario('smoke', { ok: true, hasUpdate: true, latestVersion: '9.9.9' });
  await smk.advance(2500);
  results.captureSmoke = {
    captureCalls: cap.fetches.filter(f => f.url.startsWith('/api/update/check')).length,
    smokeCalls: smk.fetches.filter(f => f.url.startsWith('/api/update/check')).length,
  };

  // 3) Installed mode when network fails -> 1 silent call, icon hidden, 0 toasts
  const instErr = runScenario('installed', { __throw: true });
  await instErr.advance(2500);
  results.installedError = {
    autoCalls: instErr.fetches.filter(f => f.url.startsWith('/api/update/check')).length,
    dlHidden: instErr.getEl('btn-update-download').classList.contains('hidden'),
    toasts: instErr.toasts,
  };

  // 4) Live mode when up-to-date -> 1 silent call, icon hidden, 0 toasts
  const liveCurrent = runScenario('live', { ok: true, hasUpdate: false, currentVersion: '1.2.3', latestVersion: '1.2.3' });
  await liveCurrent.advance(2500);
  results.liveCurrent = {
    autoCalls: liveCurrent.fetches.filter(f => f.url.startsWith('/api/update/check')).length,
    dlHidden: liveCurrent.getEl('btn-update-download').classList.contains('hidden'),
    toasts: liveCurrent.toasts,
  };

  console.log(JSON.stringify(results));
})().catch(err => { console.error(err); process.exit(1); });
"""
    proc = subprocess.run(['node', '-e', harness], cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, f'Node harness failed:\nSTDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}'
    res = json.loads(proc.stdout.strip())

    # Demo: strictly 0 update-check calls, icon hidden, manual click shows guidance toast
    assert res['demo']['autoCalls'] == 0
    assert res['demo']['totalCalls'] == 0
    assert res['demo']['dlHidden'] is True
    assert any('离线' in t or '实时' in t or 'Live' in t for t in res['demo']['toasts'])

    # Live with update: exactly 1 silent startup check, download icon shown with target version, triggers allowlisted open & manual force=1
    assert res['liveUpdate']['autoCalls'] == 1
    assert res['liveUpdate']['autoToasts'] == []
    assert res['liveUpdate']['dlVisible'] is True
    assert '9.9.9' in res['liveUpdate']['dlTitle']
    assert '9.9.9' in (res['liveUpdate']['dlAria'] or '')
    assert res['liveUpdate']['openCallCount'] == 1
    assert 'AgentBench-Setup-9.9.9-win-x64.exe' in res['liveUpdate']['openBody']
    assert res['liveUpdate']['manualForceCalls'] == 1
    assert any('9.9.9' in t for t in res['liveUpdate']['totalToasts'])

    # Browser open failure -> fallback link becomes visible with allowlisted URL
    assert res['liveFallback']['fallbackHidden'] is False
    assert 'AgentBench-Setup-9.9.9-win-x64.exe' in res['liveFallback']['fallbackHref']

    # Capture & Smoke: strictly 0 calls
    assert res['captureSmoke']['captureCalls'] == 0
    assert res['captureSmoke']['smokeCalls'] == 0

    # Installed network error: 1 silent check, icon hidden, 0 error toasts
    assert res['installedError']['autoCalls'] == 1
    assert res['installedError']['dlHidden'] is True
    assert res['installedError']['toasts'] == []

    # Live up-to-date: 1 silent check, icon hidden, 0 toasts
    assert res['liveCurrent']['autoCalls'] == 1
    assert res['liveCurrent']['dlHidden'] is True
    assert res['liveCurrent']['toasts'] == []


# ===========================================================================
# F4 / A05: Hot config reload (64k -> 128k) on existing, new, log, switch & restart
# ===========================================================================

def test_f4_hot_config_reload_64k_to_128k_matrix(tmp_path, monkeypatch):
    monkeypatch.delenv('CODEX_MODEL_CONTEXT_WINDOW', raising=False)
    monkeypatch.delenv('CLAUDE_CODE_MAX_CONTEXT_TOKENS', raising=False)
    monkeypatch.setattr(BC, '_catalog_entry', lambda _model: {})

    cx_root = tmp_path / 'codex-hot'
    sess_dir = cx_root / 'sessions' / '2027' / '01' / '02'
    sess_dir.mkdir(parents=True)
    cfg_path = cx_root / 'config.toml'
    cfg_path.write_text('model = "synth-A"\nmodel_context_window = 64000\n', encoding='utf-8')

    now_s = time.time()
    # Existing session without explicit log window
    s1_file = sess_dir / 'rollout-existing.jsonl'
    s1_file.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'turn_context', 'timestamp': now_s - 20, 'payload': {'model': 'synth-A'}},
        {'type': 'event_msg', 'timestamp': now_s - 10, 'payload': {
            'type': 'token_count',
            'info': {'last_token_usage': {'input_tokens': 16000, 'output_tokens': 100}},
        }},
    ]) + '\n', encoding='utf-8')

    # Existing session WITH explicit log window (200k) -> must NOT be overwritten by config
    s_log_file = sess_dir / 'rollout-explicit-log.jsonl'
    s_log_file.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'turn_context', 'timestamp': now_s - 18, 'payload': {'model': 'synth-A'}},
        {'type': 'event_msg', 'timestamp': now_s - 8, 'payload': {
            'type': 'token_count',
            'info': {
                'model_context_window': 200000,
                'last_token_usage': {'input_tokens': 20000, 'output_tokens': 100},
            },
        }},
    ]) + '\n', encoding='utf-8')

    ad = LA.Adapter(
        'codex', 'Codex', ('codex.exe',), '.codex',
        root=cx_root, sessions_subdir='sessions', session_glob='*/*/*/rollout-*.jsonl',
    )
    db_path = tmp_path / 'f4-store.sqlite3'
    store1 = CWS.ContextWindowStore(db_path)
    monkeypatch.setattr(
        LA, 'discover_processes',
        lambda _adapters: {'codex': {'running': True, 'main_pid': 9001, 'pids': [9001], 'session_ids': set()}},
    )

    svc1 = LA.LiveAgentService(adapters=(ad,))
    svc1.set_ctx_store(store1)
    svc1.refresh_once()
    snap_before = svc1.snapshot()
    by_sid_before = {a['session_id']: a for a in snap_before['agents']}
    assert by_sid_before['rollout-existing']['context_window'] == 64000
    assert by_sid_before['rollout-existing']['context_window_source'] == 'config'
    assert by_sid_before['rollout-existing']['context_ratio'] == pytest.approx(16000 / 64000, rel=1e-5)
    assert by_sid_before['rollout-explicit-log']['context_window'] == 200000
    assert by_sid_before['rollout-explicit-log']['context_window_source'] == 'log'
    assert by_sid_before['rollout-explicit-log']['context_ratio'] == pytest.approx(20000 / 200000, rel=1e-5)

    # Hot-edit config.toml from 64000 -> 128000 (without modifying s1_file!)
    cfg_path.write_text('model = "synth-A"\nmodel_context_window = 128000\n', encoding='utf-8')
    # Also create a brand-new session s2 after the config edit
    s2_file = sess_dir / 'rollout-new.jsonl'
    s2_file.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'turn_context', 'timestamp': now_s - 5, 'payload': {'model': 'synth-A'}},
        {'type': 'event_msg', 'timestamp': now_s - 2, 'payload': {
            'type': 'token_count',
            'info': {'last_token_usage': {'input_tokens': 16000, 'output_tokens': 80}},
        }},
    ]) + '\n', encoding='utf-8')

    svc1.refresh_once()
    snap_after = svc1.snapshot()
    by_sid_after = {a['session_id']: a for a in snap_after['agents']}
    # 1) Existing session without explicit log updates to 128k on next refresh
    assert by_sid_after['rollout-existing']['context_window'] == 128000
    assert by_sid_after['rollout-existing']['context_window_source'] == 'config'
    assert by_sid_after['rollout-existing']['context_ratio'] == pytest.approx(16000 / 128000, rel=1e-5)
    # 2) New session immediately gets 128k
    assert by_sid_after['rollout-new']['context_window'] == 128000
    assert by_sid_after['rollout-new']['context_window_source'] == 'config'
    assert by_sid_after['rollout-new']['context_ratio'] == pytest.approx(16000 / 128000, rel=1e-5)
    # 3) Explicit log session is NOT overwritten by config hot-reload
    assert by_sid_after['rollout-explicit-log']['context_window'] == 200000
    assert by_sid_after['rollout-explicit-log']['context_window_source'] == 'log'
    assert by_sid_after['rollout-explicit-log']['context_ratio'] == pytest.approx(20000 / 200000, rel=1e-5)

    # 3b) Even if cached config_snapshot in BenchCore still holds old 64k/config,
    #     resolve_agent_model_state picks up the live hot-reloaded 128k/config!
    stale_base = {
        'agent': 'codex',
        'configured_model': 'synth-A',
        'context_window': 64000,
        'context_window_source': 'config',
    }
    merged_hot = BC.resolve_agent_model_state(
        stale_base,
        {'sources': snap_after['sources'], 'agents': [by_sid_after['rollout-existing']]},
        ctx_store=store1,
    )
    assert merged_hot['context_window'] == 128000
    assert merged_hot['context_window_source'] == 'config'
    assert merged_hot['context_ratio'] == pytest.approx(16000 / 128000, rel=1e-5)

    # 4) Model switch after hot-reload using per-model config (Qoder settings.json)
    q_root = tmp_path / 'qoder-hot'
    q_proj = q_root / 'projects' / 'p1'
    q_proj.mkdir(parents=True)
    q_cfg = q_root / 'settings.json'
    q_cfg.write_text(json.dumps({
        'providers': {'p': {'models': [{'id': 'q-model-a', 'contextWindow': 64000}]}},
    }), encoding='utf-8')
    q_file = q_proj / 's-hot.jsonl'
    q_file.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'assistant', 'timestamp': now_s - 10, 'uuid': 'u1', 'message': {
            'model': 'q-model-a', 'usage': {'input_tokens': 16000, 'output_tokens': 50, 'request_id': 'req1'},
            'content': [{'type': 'text', 'text': 'hi'}],
        }},
    ]) + '\n', encoding='utf-8')
    q_ad = LA.Adapter('qoder', 'Qoder', ('Qoder.exe',), '.qoder', root=q_root)
    q_st = LA.SessionState(q_ad, q_file, 'p1', 's-hot', ctx_store=store1)
    q_st.read_new()
    assert q_st.snapshot(now_s, running=True)['context_window'] == 64000

    # Hot-edit q-model-a: 64000 -> 128000
    q_cfg.write_text(json.dumps({
        'providers': {'p': {'models': [{'id': 'q-model-a', 'contextWindow': 128000}]}},
    }), encoding='utf-8')
    q_snap2 = q_st.snapshot(now_s, running=True)
    assert q_snap2['context_window'] == 128000
    assert q_snap2['context_ratio'] == pytest.approx(16000 / 128000, rel=1e-5)

    # Switch to unconfigured q-model-b -> unknown (never inherits 128k)
    with q_file.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps({
            'type': 'assistant', 'timestamp': now_s - 2, 'uuid': 'u2', 'message': {
                'model': 'q-model-b', 'usage': {'input_tokens': 16000, 'output_tokens': 50, 'request_id': 'req2'},
                'content': [{'type': 'text', 'text': 'hi2'}],
            },
        }) + '\n')
    q_st.read_new()
    q_snap3 = q_st.snapshot(now_s, running=True)
    assert q_snap3['model'] == 'q-model-b'
    assert q_snap3['context_window'] is None
    assert q_snap3['context_window_source'] == 'unknown'
    assert q_snap3['context_ratio'] is None
    assert q_snap3['last_input_tokens'] == 16000

    # 5) Across cold restart (brand-new LiveAgentService & ContextWindowStore on same db/files)
    store2 = CWS.ContextWindowStore(db_path)
    svc2 = LA.LiveAgentService(adapters=(ad,))
    svc2.set_ctx_store(store2)
    svc2.refresh_once()
    by_sid_restart = {a['session_id']: a for a in svc2.snapshot()['agents']}
    assert by_sid_restart['rollout-existing']['context_window'] == 128000
    assert by_sid_restart['rollout-existing']['context_window_source'] == 'config'
    assert by_sid_restart['rollout-new']['context_window'] == 128000
    assert by_sid_restart['rollout-explicit-log']['context_window'] == 200000
    assert by_sid_restart['rollout-explicit-log']['context_window_source'] == 'log'


# ===========================================================================
# A06: Release tag gate, provenance manifest, dynamic runtime inventory & docs
# ===========================================================================

def test_a06_release_tag_gate_and_workflow_contract(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location('check_release_mod', ROOT / 'tools' / 'check_release.py')
    assert spec and spec.loader
    cr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cr)

    # 1) Candidate verification via workflow_dispatch never publishes
    cand = cr.verify_release_tag('refs/heads/main', '1.2.3', event_name='workflow_dispatch', workflow_version='1.2.3')
    assert cand['ok'] is True and cand['channel'] == 'candidate' and cand['publishAllowed'] is False

    # 2) Exact stable tag matches and enables publish
    (tmp_path / 'RELEASE_NOTES_1.2.3.md').write_text('# Notes\n', encoding='utf-8')
    pub = cr.verify_release_tag(
        'refs/tags/v1.2.3', '1.2.3', event_name='push', workflow_version='1.2.3',
        require_release_notes=True, root=tmp_path,
    )
    assert pub['ok'] is True and pub['channel'] == 'public' and pub['publishAllowed'] is True

    # 3) Negative cases: prerelease tag, mismatched version tag, missing v prefix, workflow mismatch, missing notes
    for bad_ref, ver, wf_ver in (
        ('refs/tags/v1.2.3-rc1', '1.2.3', '1.2.3'),
        ('refs/tags/v1.2.2', '1.2.3', '1.2.3'),
        ('refs/tags/1.2.3', '1.2.3', '1.2.3'),
        ('refs/heads/main', '1.2.3', '1.2.3'),
        ('refs/tags/v1.2.3', '1.2.3', '1.2.2'),
        ('refs/tags/v1.2.3-rc1', '1.2.3-rc1', '1.2.3-rc1'),
    ):
        with pytest.raises(ValueError):
            cr.verify_release_tag(bad_ref, ver, event_name='push', workflow_version=wf_ver, root=tmp_path)

    with pytest.raises(ValueError, match='RELEASE_NOTES_9.9.9.md'):
        cr.verify_release_tag('refs/tags/v9.9.9', '9.9.9', event_name='push', workflow_version='9.9.9',
                              require_release_notes=True, root=tmp_path)

    # 4) Inspect .github/workflows/release.yml contract
    wf = (ROOT / '.github' / 'workflows' / 'release.yml').read_text(encoding='utf-8')
    assert "if: startsWith(github.ref, 'refs/tags/v')" not in wf
    assert "needs.windows-build.outputs.publish_allowed == 'true'" in wf
    assert "github.ref == format('refs/tags/v{0}', needs.windows-build.outputs.release_version)" in wf
    # GitHub Actions rejects `env.*` inside job-level `if:` expressions; ensure none appear there.
    for line in wf.splitlines():
        if line.startswith('    if:'):
            assert 'env.' not in line, f'Invalid env context in job-level if: {line}'
    assert '--verify-release-tag' in wf
    assert '--release-gate' in wf
    assert 'provenance.json' in wf
    assert 'environment:' in wf
    assert "! grep -q $'\\r' dist/SHA256SUMS.txt" in wf

    # 5) Sync CONTRIBUTING.md reference bank count with tools/banks.json
    banks = json.loads((ROOT / 'tools' / 'banks.json').read_text(encoding='utf-8'))
    contrib = (ROOT / 'CONTRIBUTING.md').read_text(encoding='utf-8')
    assert '9 份参考数据' not in contrib
    assert f'{len(banks)} 份' in contrib


def test_a06_dynamic_inventory_provenance_and_tamper_blocking(tmp_path):
    import importlib.util
    from zipfile import ZipFile

    spec = importlib.util.spec_from_file_location('build_installer_a06', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    bi = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bi)

    # Build a synthetic mini-repo with dynamic release-files.txt (NOT hardcoded 221)
    repo = tmp_path / 'mini-repo'
    runtime_files = {
        'run_demo.py': b'print("ok")\n',
        'backend_server.py': b'pass\n',
        'app/agent_registry.py': b'pass\n',
        'app/bench_core.py': b'pass\n',
        'app/tls_http.py': b'pass\n',
        'app/agent_discovery/__init__.py': b'pass\n',
        'app/agent_discovery/resolver.py': b'pass\n',
        'app/agent_discovery/validation.py': b'pass\n',
        'app/agent_discovery/catalog.py': b'pass\n',
        'app/extra_runtime_mod.py': b'# dynamic runtime module\n',
        'web/index.html': b'<!doctype html>\n',
        'web/app.js': b'// ok\n',
        'web/discovery.js': b'// ok\n',
        'requirements.txt': b'fastapi==0.1.0\n',
        'constraints.txt': b'fastapi==0.1.0\n',
        'version.py': b'APP_VERSION = "1.2.3"\n',
        'app/data/sample_bank.json': b'{"ok":true}\n',
    }
    for rel, content in runtime_files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    (repo / 'release-files.txt').write_text(
        ''.join(f'runtime {rel}\n' for rel in sorted(runtime_files)),
        encoding='utf-8',
    )
    (repo / 'tools').mkdir(exist_ok=True)
    bank_sha = bi._sha256(repo / 'app/data/sample_bank.json')
    (repo / 'tools' / 'banks.json').write_text(
        json.dumps({'sample_bank.json': bank_sha}), encoding='utf-8',
    )

    out_dir = tmp_path / 'out'
    out_dir.mkdir()

    def _build_bundle(tag: str, *, omit: set[str] | None = None, tamper_content: dict[str, bytes] | None = None,
                      corrupt_exe: bool = False, bad_sums: bool = False, leak_prov_path: bool = False,
                      crlf_sums: bool = False):
        omit = omit or set()
        tamper_content = tamper_content or {}
        d = out_dir / tag
        d.mkdir(parents=True, exist_ok=True)
        zip_path = d / 'AgentBench-1.2.3-win-x64.zip'
        exe_path = d / 'AgentBench-Setup-1.2.3-win-x64.exe'
        prov_path = d / 'AgentBench-1.2.3-provenance.json'
        sums_path = d / 'SHA256SUMS.txt'

        with ZipFile(zip_path, 'w') as zf:
            manifest = {
                'app': 'Agent Bench',
                'version': '1.2.3',
                'hasNativeHost': False,
                'embeddedPython': False,
                'runtimeExpectedCount': len(runtime_files),
            }
            zf.writestr('install-manifest.json', json.dumps(manifest))
            for rel, content in sorted(runtime_files.items()):
                if rel in omit:
                    continue
                zf.writestr(rel, tamper_content.get(rel, content))

        zip_bytes = zip_path.read_bytes()
        exe_path.write_bytes(b'MZ-STUB' + (b'REPLACED-BYTES' if corrupt_exe else zip_bytes))

        with ZipFile(zip_path, 'r') as zf:
            arc_count = len(zf.namelist())
        prov = bi.build_provenance_manifest(
            root=repo,
            version='1.2.3',
            built_at='2027-01-02T10:00:00+00:00',
            include_host=False,
            embedded_python=False,
            setup_path=exe_path,
            portable_path=zip_path,
            archive_entry_count=arc_count,
        )
        if leak_prov_path:
            prov['leakedNote'] = str(Path.home())
        prov_path.write_text(json.dumps(prov, indent=2) + '\n', encoding='utf-8', newline='\n')

        sums_text = (
            f"{'0' * 64 if bad_sums else bi._sha256(exe_path)}  {exe_path.name}\n"
            f"{bi._sha256(zip_path)}  {zip_path.name}\n"
            f"{bi._sha256(prov_path)}  {prov_path.name}\n"
        )
        if crlf_sums:
            sums_path.write_bytes(sums_text.replace('\n', '\r\n').encode('utf-8'))
        else:
            sums_path.write_text(sums_text, encoding='utf-8', newline='\n')
        return exe_path, zip_path, sums_path, prov_path

    # Positive baseline: full dynamic inventory + embedded payload + provenance + pure-LF checksums passes
    exe_ok, zip_ok, sums_ok, prov_ok = _build_bundle('ok')
    assert b'\r' not in sums_ok.read_bytes()
    assert b'\r' not in prov_ok.read_bytes()
    bi_src = (ROOT / 'tools' / 'build_installer.py').read_text(encoding='utf-8')
    assert "checksums_path.write_text(checksums, encoding='utf-8', newline='\\n')" in bi_src
    assert "provenance_path.write_text(" in bi_src and "newline='\\n'" in bi_src.split("provenance_path.write_text(", 1)[1][:160]
    res = bi.verify_release_artifacts(
        exe_ok, zip_ok, sums_ok,
        expected_version='1.2.3',
        require_embedded_python=False,
        provenance_path=prov_ok,
        verify_full_inventory=True,
        source_root=repo,
        verify_embedded_payload=True,
    )
    assert res['ok'] is True
    assert res['runtimeExpectedCount'] == len(runtime_files)
    prov_doc = json.loads(prov_ok.read_text(encoding='utf-8'))
    assert prov_doc['inventory']['runtimeExpectedCount'] == len(runtime_files)
    assert prov_doc['digests']['referenceBanks'] == {'app/data/sample_bank.json': bank_sha}
    assert str(repo) not in prov_ok.read_text(encoding='utf-8')

    # Negative 1: Missing one runtime file listed in release-files.txt -> BLOCKED
    exe_m, zip_m, sums_m, prov_m = _build_bundle('missing-runtime', omit={'app/extra_runtime_mod.py'})
    with pytest.raises(SystemExit, match='Missing runtime files from release-files.txt'):
        bi.verify_release_artifacts(
            exe_m, zip_m, sums_m,
            expected_version='1.2.3', provenance_path=prov_m,
            verify_full_inventory=True, source_root=repo, verify_embedded_payload=True,
        )

    # Negative 2: Runtime file byte tampered inside ZIP -> BLOCKED
    exe_t, zip_t, sums_t, prov_t = _build_bundle('tampered-file', tamper_content={'app/extra_runtime_mod.py': b'# tampered\n'})
    with pytest.raises(SystemExit, match='Runtime file byte mismatch'):
        bi.verify_release_artifacts(
            exe_t, zip_t, sums_t,
            expected_version='1.2.3', provenance_path=prov_t,
            verify_full_inventory=True, source_root=repo, verify_embedded_payload=True,
        )

    # Negative 3: Installer EXE replaced (no longer embeds portable ZIP) -> BLOCKED
    exe_r, zip_r, sums_r, prov_r = _build_bundle('replaced-exe', corrupt_exe=True)
    with pytest.raises(SystemExit, match='does not embed the exact portable ZIP'):
        bi.verify_release_artifacts(
            exe_r, zip_r, sums_r,
            expected_version='1.2.3', provenance_path=prov_r,
            verify_full_inventory=True, source_root=repo, verify_embedded_payload=True,
        )

    # Negative 4: SHA256SUMS mismatch -> BLOCKED
    exe_s, zip_s, sums_s, prov_s = _build_bundle('bad-sums', bad_sums=True)
    with pytest.raises(SystemExit, match='SHA256SUMS mismatch'):
        bi.verify_release_artifacts(
            exe_s, zip_s, sums_s,
            expected_version='1.2.3', provenance_path=prov_s,
            verify_full_inventory=True, source_root=repo, verify_embedded_payload=True,
        )

    # Negative 5: Host/private path leaked into provenance -> BLOCKED
    exe_l, zip_l, sums_l, prov_l = _build_bundle('leak-prov', leak_prov_path=True)
    with pytest.raises(SystemExit, match='leaked into provenance'):
        bi.verify_release_artifacts(
            exe_l, zip_l, sums_l,
            expected_version='1.2.3', provenance_path=prov_l,
            verify_full_inventory=True, source_root=repo, verify_embedded_payload=True,
        )

    # Negative 6: CRLF line endings in SHA256SUMS.txt (breaks GNU sha256sum -c on Ubuntu) -> BLOCKED
    exe_c, zip_c, sums_c, prov_c = _build_bundle('crlf-sums', crlf_sums=True)
    assert b'\r\n' in sums_c.read_bytes()
    with pytest.raises(SystemExit, match='CR/CRLF'):
        bi.verify_release_artifacts(
            exe_c, zip_c, sums_c,
            expected_version='1.2.3', provenance_path=prov_c,
            verify_full_inventory=True, source_root=repo, verify_embedded_payload=True,
        )


