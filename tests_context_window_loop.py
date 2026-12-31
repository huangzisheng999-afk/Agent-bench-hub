"""Closed-loop tests for real-signal context window detection, persistence, APIs, and UI contracts."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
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
import live_agents as LA
import live_monitor as LM


# ---------------------------------------------------------------------------
# 1. Error-limit extraction (multi-provider, anti-false-positive on max_tokens)
# ---------------------------------------------------------------------------

def test_extract_error_context_limit_patterns_and_guards():
    assert CWS.extract_error_context_limit(
        "This model's maximum context length is 131072 tokens. However, your messages resulted in 140500 tokens."
    ) == 131072
    assert CWS.extract_error_context_limit(
        {'error': {'type': 'invalid_request_error', 'message': 'prompt is too long: 205120 tokens > 200000 maximum'}}
    ) == 200000
    assert CWS.extract_error_context_limit(
        'The input token count (1,632,254) exceeds the maximum number of tokens allowed (1,048,576).'
    ) == 1048576
    assert CWS.extract_error_context_limit(
        '请求失败：输入上下文长度超过模型上限 256,000 tokens'
    ) == 256000
    # Must NEVER confuse max_output_tokens errors with context window
    assert CWS.extract_error_context_limit(
        'max_output_tokens (128000) exceeds maximum output token limit (64000)'
    ) is None
    assert CWS.extract_error_context_limit('HTTP 429 rate limit exceeded: 50000 tokens per minute') is None


# ---------------------------------------------------------------------------
# 2. Process cmdline, workspace cwd config, and OpenCode local cache
# ---------------------------------------------------------------------------

def test_cmdline_project_config_and_opencode_local_cache(tmp_path):
    assert CWS.extract_cmdline_context_window('claude', ['claude.exe', '--autocompact', '240000']) == 240000
    assert CWS.extract_cmdline_context_window('claude', ['claude.exe', '--model', 'claude-opus-4-6[1m]']) == 1_000_000
    assert CWS.extract_cmdline_context_window('codex', ['codex.exe', '-c', 'model_context_window=300000']) == 300000
    assert CWS.extract_cmdline_context_window('ollama', ['ollama.exe', '--num-ctx=65536']) == 65536

    # Project-level cwd override beats empty global config
    proj = tmp_path / 'my-repo'
    (proj / '.claude').mkdir(parents=True)
    (proj / '.claude' / 'settings.local.json').write_text(
        json.dumps({'env': {'CLAUDE_CODE_MAX_CONTEXT_TOKENS': '280000'}}), encoding='utf-8',
    )
    cl_ad = LA.Adapter('claude', 'Claude', ('claude.exe',), '.claude', root=tmp_path / 'empty-claude')
    assert LA.resolve_context_window(cl_ad, 'claude-sonnet-4-6', cwd=proj) == (280000, 'config')

    # OpenCode local models.dev cache JSON inside data_root
    oc_root = tmp_path / 'opencode-data'
    oc_root.mkdir()
    (oc_root / 'models.json').write_text(json.dumps({
        'deepseek': {
            'models': {
                'deepseek-v4.1-flash': {'limit': {'context': 262144, 'output': 32768}},
            },
        },
    }), encoding='utf-8')
    oc_ad = LA.Adapter('opencode', 'OpenCode', ('opencode.exe',), '.local/share/opencode', root=oc_root)
    assert LA.resolve_context_window(oc_ad, 'deepseek-v4.1-flash', provider='deepseek') == (262144, 'config')


# ---------------------------------------------------------------------------
# 3. Ollama loopback runtime /api/ps & /api/show (never guesses GGUF arch max)
# ---------------------------------------------------------------------------

def test_ollama_loopback_runtime_query_honesty():
    state = {'mode': 'ps'}

    class FakeOllama(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == '/api/ps':
                models = [{'name': 'qwen3:14b', 'context_length': 32768}] if state['mode'] == 'ps' else []
                body = json.dumps({'models': models}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

        def do_POST(self):
            if self.path == '/api/show':
                _len = int(self.headers.get('Content-Length', '0') or 0)
                if _len:
                    self.rfile.read(_len)
                if state['mode'] == 'show_param':
                    payload = {'parameters': 'temperature 0.7\nnum_ctx 16384\n', 'model_info': {'llama.context_length': 131072}}
                else:
                    # Only GGUF architectural max, no active num_ctx -> must NOT fabricate 131072!
                    payload = {'parameters': 'temperature 0.7\n', 'model_info': {'llama.context_length': 131072}}
                body = json.dumps(payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

    server = HTTPServer(('127.0.0.1', 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        ep = f'http://127.0.0.1:{server.server_port}'
        win, detail = CWS.query_local_runtime_window('ollama', 'qwen3:14b', endpoint=ep, force=True)
        assert win == 32768 and '/api/ps' in detail

        state['mode'] = 'show_param'
        win2, detail2 = CWS.query_local_runtime_window('ollama', 'qwen3:14b', endpoint=ep, force=True)
        assert win2 == 16384 and 'num_ctx' in detail2

        state['mode'] = 'show_gguf_only'
        win3, _ = CWS.query_local_runtime_window('ollama', 'qwen3:14b', endpoint=ep, force=True)
        assert win3 is None

        # Non-loopback URLs are strictly rejected
        win_ext, _ = CWS.query_local_runtime_window('ollama', 'qwen3:14b', endpoint='https://example.com', force=True)
        assert win_ext is None
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 4. Cross-session compaction (Claude/Antigravity/Codex/Sawtooth), error_limit,
#    self-invalidation, ratio derivation, and Codex cumulative input isolation
# ---------------------------------------------------------------------------

def test_cross_session_compaction_invalidation_error_limit_and_codex_peak(tmp_path):
    store = CWS.ContextWindowStore(tmp_path / 'bench.sqlite3')
    now_s = time.time()

    # A) Claude session 1 triggers compact_boundary -> persists across brand-new session 2
    cl_root = tmp_path / 'claude'
    cl_ad = LA.Adapter('claude', 'Claude', ('claude.exe',), '.claude', root=cl_root, sessions_subdir='projects')
    s1 = cl_root / 'projects' / 'proj1' / 'sess1.jsonl'
    s1.parent.mkdir(parents=True)
    s1.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'user', 'timestamp': now_s - 20, 'message': {'role': 'user', 'content': 'analyze repo'}},
        {'type': 'assistant', 'timestamp': now_s - 15, 'message': {
            'id': 'm1', 'model': 'claude-sonnet-4-6',
            'usage': {'input_tokens': 160000, 'cache_read_input_tokens': 8000, 'cache_creation_input_tokens': 0, 'output_tokens': 400},
            'content': [{'type': 'text', 'text': 'working'}],
        }},
        {'type': 'system', 'subtype': 'compact_boundary', 'timestamp': now_s - 10,
         'compactMetadata': {'trigger': 'auto', 'preTokens': 168000}},
    ]) + '\n', encoding='utf-8')
    st1 = LA.SessionState(cl_ad, s1, 'proj1', 'sess1', ctx_store=store)
    st1.read_new()
    snap1 = st1.snapshot(now_s, running=True)
    assert snap1['context_window'] == 168000
    assert snap1['context_window_source'] == 'compaction'
    assert snap1['compactions'] == 1

    # Brand-new Claude session 2 (no compaction yet!) automatically inherits cross-session compaction ceiling
    s2 = cl_root / 'projects' / 'proj1' / 'sess2.jsonl'
    s2.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'user', 'timestamp': now_s - 5, 'message': {'role': 'user', 'content': 'new task'}},
        {'type': 'assistant', 'timestamp': now_s - 2, 'message': {
            'id': 'm2', 'model': 'claude-sonnet-4-6',
            'usage': {'input_tokens': 84000, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0, 'output_tokens': 200},
            'content': [{'type': 'text', 'text': 'ok'}],
        }},
    ]) + '\n', encoding='utf-8')
    st2 = LA.SessionState(cl_ad, s2, 'proj1', 'sess2', ctx_store=store)
    st2.read_new()
    snap2 = st2.snapshot(now_s, running=True)
    assert snap2['context_window'] == 168000
    assert snap2['context_window_source'] == 'compaction'
    assert snap2['context_ratio'] == pytest.approx(84000 / 168000, rel=1e-4)

    # Self-invalidation guard: if session 3 surpasses 168000 * 1.15 (=193,200), stale compaction ceiling is dropped!
    s3 = cl_root / 'projects' / 'proj1' / 'sess3.jsonl'
    s3.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'user', 'timestamp': now_s - 4, 'message': {'role': 'user', 'content': 'big task'}},
        {'type': 'assistant', 'timestamp': now_s - 1, 'message': {
            'id': 'm3', 'model': 'claude-sonnet-4-6',
            'usage': {'input_tokens': 240000, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0, 'output_tokens': 120},
            'content': [{'type': 'text', 'text': 'ok'}],
        }},
    ]) + '\n', encoding='utf-8')
    st3 = LA.SessionState(cl_ad, s3, 'proj1', 'sess3', ctx_store=store)
    st3.read_new()
    snap3 = st3.snapshot(now_s, running=True)
    assert snap3['context_window'] is None
    assert snap3['context_window_source'] == 'unknown'
    assert snap3['observed_peak_input'] == 240000

    # B) Error-limit extraction upgrades source to 'error_limit' (rank 4)
    s4 = cl_root / 'projects' / 'proj1' / 'sess4.jsonl'
    s4.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'user', 'timestamp': now_s - 5, 'message': {'role': 'user', 'content': 'huge'}},
        {'type': 'assistant', 'timestamp': now_s - 3, 'message': {
            'id': 'm4', 'model': 'claude-sonnet-4-6', 'content': [{'type': 'text', 'text': 'prompt is too long: 1005000 tokens > 1000000 maximum'}],
        }, 'isApiErrorMessage': True},
    ]) + '\n', encoding='utf-8')
    st4 = LA.SessionState(cl_ad, s4, 'proj1', 'sess4', ctx_store=store)
    st4.read_new()
    snap4 = st4.snapshot(now_s, running=True)
    assert snap4['context_window'] == 1_000_000
    assert snap4['context_window_source'] == 'error_limit'

    # C) Codex cumulative total_token_usage delta (e.g. 50M) MUST NOT pollute observed_peak_input!
    cx_root = tmp_path / 'codex'
    cx_ad = LA.Adapter('codex', 'Codex', ('codex.exe',), '.codex', root=cx_root)
    cx_file = cx_root / 'sessions' / '2026' / '12' / '31' / 'rollout-1.jsonl'
    cx_file.parent.mkdir(parents=True)
    cx_file.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'turn_context', 'timestamp': now_s - 10, 'payload': {'model': 'gpt-6.3-astra'}},
        {'type': 'event_msg', 'timestamp': now_s - 5, 'payload': {
            'type': 'token_count',
            'info': {
                'model_context_window': 828400,
                'total_token_usage': {'input_tokens': 55_000_000, 'output_tokens': 200_000, 'cached_input_tokens': 40_000_000},
                'last_token_usage': {'input_tokens': 210_000, 'output_tokens': 800, 'cached_input_tokens': 180_000},
            },
        }},
    ]) + '\n', encoding='utf-8')
    st_cx = LA.SessionState(cx_ad, cx_file, 'p', 'r1', ctx_store=store)
    st_cx.read_new()
    snap_cx = st_cx.snapshot(now_s, running=True)
    assert snap_cx['last_input_tokens'] == 210_000
    assert snap_cx['observed_peak_input'] == 210_000
    assert snap_cx['context_window'] == 828400
    assert snap_cx['context_window_source'] == 'log'


def test_qoder_derived_ratio_fallback_when_runtime_config_missing(tmp_path):
    q_root = tmp_path / 'qoder'
    q_ad = LA.Adapter('qoder', 'Qoder', ('Qoder.exe',), '.qoder', root=q_root)
    qf = q_root / 'projects' / 'p' / 's1.jsonl'
    qf.parent.mkdir(parents=True)
    now_s = time.time()
    qf.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'assistant', 'timestamp': now_s - 10, 'uuid': 'a1', 'message': {
            'model': 'custom-qoder-model',
            'usage': {'input_tokens': 40000, 'output_tokens': 100, 'context_usage_ratio': 0.20, 'request_id': 'r1'},
            'content': [{'type': 'text', 'text': 'step 1'}],
        }},
        {'type': 'assistant', 'timestamp': now_s - 5, 'uuid': 'a2', 'message': {
            'model': 'custom-qoder-model',
            'usage': {'input_tokens': 60000, 'output_tokens': 100, 'context_usage_ratio': 0.30, 'request_id': 'r2'},
            'content': [{'type': 'text', 'text': 'step 2'}],
        }},
    ]) + '\n', encoding='utf-8')
    st = LA.SessionState(q_ad, qf, 'p', 's1')
    st.read_new()
    snap = st.snapshot(now_s, running=True)
    assert snap['context_window'] == 200000
    assert snap['context_window_source'] == 'derived_ratio'


# ---------------------------------------------------------------------------
# 5. Full API closed loop: /models -> endpoint catalog + /api/monitor/context-window
#    (provenance, detect, manual override save/persist/clear)
# ---------------------------------------------------------------------------

def test_context_window_api_closed_loop_and_endpoint_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', '')
    store_home = tmp_path / 'bench-home'
    monkeypatch.setattr(BC, 'APP_HOME', store_home)

    # Mock OpenAI /models server with real context_length
    class FakeModels(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path.endswith('/models'):
                body = json.dumps({
                    'data': [{'id': 'acme/ctx-test-model', 'context_length': 196608, 'max_output_tokens': 16384}],
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

    server = HTTPServer(('127.0.0.1', 0), FakeModels)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        state1 = BS.BenchBackendState(use_live_host=False, installed=True, auto_weather=False, allow_geo_sync=False)
        try:
            client1 = TestClient(BS.create_app(state1))
            # 1) Endpoint /models fetch persists contextWindow into ctx_store endpoint catalog
            ep_url = f'http://127.0.0.1:{server.server_port}/v1'
            r_models = client1.post(
                '/api/fingerprint/models',
                headers={'X-Bench-Fingerprint': '1'},
                json={'protocol': 'openai', 'endpoint': ep_url, 'apiKey': ''},
            )
            assert r_models.status_code == 200
            win, host = state1.ctx_store.lookup_endpoint_window('acme/ctx-test-model', ep_url)
            assert win == 196608 and host == f'http://127.0.0.1:{server.server_port}'
            # Different endpoint host with conflicting limit stays isolated
            state1.ctx_store.record_endpoint_models('https://other-relay.example/v1', {
                'acme/ctx-test-model': {'contextWindow': 65536},
            })
            assert state1.ctx_store.lookup_endpoint_window('acme/ctx-test-model', ep_url)[0] == 196608
            assert state1.ctx_store.lookup_endpoint_window('acme/ctx-test-model', 'https://other-relay.example/v1')[0] == 65536
            # Without endpoint_url, conflicting endpoints return None (never guess!)
            assert state1.ctx_store.lookup_endpoint_window('acme/ctx-test-model', '')[0] is None

            # 2) Guard enforces X-Bench-Fingerprint header on override/detect
            r_unauth = client1.post('/api/monitor/context-window/override', json={
                'agent': 'antigravity', 'model': 'gemini-4-neon-xhigh', 'contextWindow': 1_000_000,
            })
            assert r_unauth.status_code == 403

            # 3) Save manual calibration override + check provenance
            r_save = client1.post(
                '/api/monitor/context-window/override',
                headers={'X-Bench-Fingerprint': '1'},
                json={
                    'agent': 'antigravity',
                    'model': 'gemini-4-neon-xhigh',
                    'contextWindow': 1_000_000,
                    'note': '官网 1M 档',
                },
            )
            assert r_save.status_code == 200
            data_save = r_save.json()
            assert data_save['ok'] is True
            assert data_save['provenance']['resolvedWindow'] == 1_000_000
            assert data_save['provenance']['resolvedSource'] == 'user_override'
            assert data_save['provenance']['overrideNote'] == '官网 1M 档'

            # 4) GET provenance & POST detect endpoints
            r_get = client1.get('/api/monitor/context-window', params={
                'agent': 'antigravity', 'model': 'gemini-4-neon-xhigh',
            })
            assert r_get.status_code == 200
            assert r_get.json()['resolvedWindow'] == 1_000_000
            assert len(r_get.json()['layers']) == 7

            r_det = client1.post(
                '/api/monitor/context-window/detect',
                headers={'X-Bench-Fingerprint': '1'},
                json={'agent': 'antigravity', 'model': 'gemini-4-neon-xhigh'},
            )
            assert r_det.status_code == 200
            assert r_det.json()['ok'] is True
        finally:
            state1.stop()

        # 5) Restart backend on same store_home -> override persists & clears cleanly
        state2 = BS.BenchBackendState(use_live_host=False, installed=True, auto_weather=False, allow_geo_sync=False)
        try:
            client2 = TestClient(BS.create_app(state2))
            r_get2 = client2.get('/api/monitor/context-window', params={
                'agent': 'antigravity', 'model': 'gemini-4-neon-xhigh',
            })
            assert r_get2.status_code == 200
            assert r_get2.json()['resolvedWindow'] == 1_000_000
            assert r_get2.json()['resolvedSource'] == 'user_override'

            r_clear = client2.post(
                '/api/monitor/context-window/override',
                headers={'X-Bench-Fingerprint': '1'},
                json={'agent': 'antigravity', 'model': 'gemini-4-neon-xhigh', 'contextWindow': None},
            )
            assert r_clear.status_code == 200
            assert r_clear.json()['provenance']['overrideWindow'] is None
            assert r_clear.json()['provenance']['resolvedWindow'] is None
        finally:
            state2.stop()
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 6. Frontend gauge hasReading + calibration modal DOM/JS contracts
# ---------------------------------------------------------------------------

def test_frontend_unbounded_gauge_and_calibration_modal_contracts():
    html = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
    app_js = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
    for marker in ('id="ctx-calib-modal"', 'id="mon-ctx-cap-btn"', 'id="ctx-calib-detect-btn"', 'id="ctx-calib-save-btn"'):
        assert marker in html
    for api_path in ('/api/monitor/context-window?', '/api/monitor/context-window/detect', '/api/monitor/context-window/override'):
        assert api_path in app_js

    node_code = (
        "const fs=require('fs'); global.window={}; "
        "eval(fs.readFileSync('web/gauges.js','utf8')); "
        "const fakeCanvas={getContext:()=>({}), clientWidth:272, clientHeight:272, width:272, height:272}; "
        "const d=new window.BenchGauges.WeatherDial(fakeCanvas,{mode:'context'}); "
        "d.setData({fraction:0, valueText:'127.4K', unitText:'已用 Token', statusText:'上限未上报', available:false, hasReading:true}); "
        "console.log(JSON.stringify({avail:d.available, hasReading:d.hasReading, target:d.target, val:d.valueText}));"
    )
    proc = subprocess.run(['node', '-e', node_code], cwd=ROOT, capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout.strip())
    assert res == {'avail': False, 'hasReading': True, 'target': 0, 'val': '127.4K'}
