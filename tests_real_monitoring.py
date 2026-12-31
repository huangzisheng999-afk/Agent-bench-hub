"""Regression tests verifying real-settings-first monitoring across all 4 audit fixes."""
from __future__ import annotations

import hashlib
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

import agent_overview as AO
import bench_core as BC
import fingerprint_plan as FP
import live_agents as LA
import live_monitor as LM
import model_identifier as MI
import model_profiles as MP
import presentation as PR
import probe_runner as PB
import backend_server as BS


# ---------------------------------------------------------------------------
# Item 1: Context window provenance, real config reading & no hardcoded caps
# ---------------------------------------------------------------------------

def test_no_hardcoded_model_or_adapter_context_windows(tmp_path, monkeypatch):
    monkeypatch.delenv('AGENT_BENCH_HOME', raising=False)
    monkeypatch.delenv('AGY_CLI_AUTO_COMPACT_OVERRIDE', raising=False)
    monkeypatch.delenv('OLLAMA_CONTEXT_LENGTH', raising=False)
    monkeypatch.delenv('CLAUDE_CODE_MAX_CONTEXT_TOKENS', raising=False)
    monkeypatch.delenv('CODEX_MODEL_CONTEXT_WINDOW', raising=False)

    for key in ('codex', 'claude', 'antigravity', 'opencode', 'dsh', 'ollama', 'zcode'):
        ad = LA.Adapter(key, key, (), '.' + key, root=tmp_path / key)
        for model in ('gpt-6.3-astra', 'claude-opus-4-6', 'gemini-4-neon-xhigh', 'deepseek-v4.1-flash'):
            win, src = LA.resolve_context_window(ad, model)
            assert win is None and src == 'unknown', (key, model, win, src)


def test_real_client_configs_context_window_codex_claude_opencode_ollama_dsh(tmp_path, monkeypatch):
    monkeypatch.delenv('AGENT_BENCH_HOME', raising=False)
    monkeypatch.delenv('CLAUDE_CODE_MAX_CONTEXT_TOKENS', raising=False)
    monkeypatch.delenv('CODEX_MODEL_CONTEXT_WINDOW', raising=False)
    monkeypatch.delenv('OLLAMA_CONTEXT_LENGTH', raising=False)

    # 1) Codex config.toml -> model_context_window
    codex_root = tmp_path / 'codex'
    codex_root.mkdir()
    (codex_root / 'config.toml').write_text(
        'model = "gpt-6.3-astra"\nmodel_context_window = 192000\n',
        encoding='utf-8',
    )
    codex_ad = LA.Adapter('codex', 'Codex', ('codex.exe',), '.codex', root=codex_root)
    assert LA.resolve_context_window(codex_ad, 'gpt-6.3-astra') == (192000, 'config')

    # 2) Claude: explicit CLAUDE_CODE_MAX_CONTEXT_TOKENS beats modelPicker description,
    #    settings.local.json overrides settings.json, and [1m] bracket suffix is parsed.
    claude_root = tmp_path / 'claude'
    claude_root.mkdir()
    (claude_root / 'settings.json').write_text(json.dumps({
        'env': {'CLAUDE_CODE_MAX_CONTEXT_TOKENS': '250000'},
        'modelPicker': {'options': [{'model': 'claude-sonnet-4-6', 'description': '1M ctx'}]},
    }), encoding='utf-8')
    claude_ad = LA.Adapter('claude', 'Claude', ('claude.exe',), '.claude', root=claude_root)
    assert LA.resolve_context_window(claude_ad, 'claude-sonnet-4-6') == (250000, 'config')
    (claude_root / 'settings.local.json').write_text(json.dumps({
        'env': {'CLAUDE_CODE_MAX_CONTEXT_TOKENS': '320000'},
    }), encoding='utf-8')
    assert LA.resolve_context_window(claude_ad, 'claude-sonnet-4-6') == (320000, 'config')
    assert LA.resolve_context_window(claude_ad, 'claude-opus-4-6[1m]') == (1_000_000, 'config')

    # 3) OpenCode opencode.json -> provider.*.models.*.limit.context
    oc_root = tmp_path / 'opencode'
    oc_root.mkdir()
    (oc_root / 'opencode.json').write_text(json.dumps({
        'model': 'custom-model',
        'provider': {
            'myprov': {
                'models': {
                    'custom-model': {'limit': {'context': 131072, 'output': 16384}},
                },
            },
        },
    }), encoding='utf-8')
    oc_ad = LA.Adapter('opencode', 'OpenCode', ('OpenCode.exe',), '.local/share/opencode',
                       root=oc_root, sessions_subdir='', sqlite_db='opencode.db')
    assert LA.resolve_context_window(oc_ad, 'custom-model') == (131072, 'config')

    # 4) Ollama local manifest params blob (application/vnd.ollama.image.params -> num_ctx)
    ol_root = tmp_path / 'ollama'
    params_bytes = json.dumps({'num_ctx': 65536}).encode('utf-8')
    digest = 'sha256:' + hashlib.sha256(params_bytes).hexdigest()
    blob_path = ol_root / 'models' / 'blobs' / digest.replace(':', '-')
    blob_path.parent.mkdir(parents=True)
    blob_path.write_bytes(params_bytes)
    manifest_path = ol_root / 'models' / 'manifests' / 'registry.ollama.ai' / 'library' / 'qwen3' / '14b'
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(json.dumps({
        'layers': [{'mediaType': 'application/vnd.ollama.image.params', 'digest': digest}],
    }), encoding='utf-8')
    ol_ad = LA.Adapter('ollama', 'Ollama', ('ollama.exe',), '.ollama', root=ol_root)
    assert LA.resolve_context_window(ol_ad, 'qwen3:14b') == (65536, 'config')

    # 5) DSH request/header explicit contextWindow MUST NOT be overwritten on snapshot()
    from compression import zstd
    dsh_root = tmp_path / 'dsh'
    dsh_file = dsh_root / 'sessions' / 'proj' / 'sid1' / 'session.v4.jsonl.zstd'
    dsh_file.parent.mkdir(parents=True)
    now_s = time.time()
    dsh_lines = '\n'.join(json.dumps(e) for e in [
        {'type': 'session', 'id': 'sid1', 'cwd': 'D:/work'},
        {'type': 'request/header', 'time': now_s - 5, 'data': {'header': {'config': {
            'provider': 'deepseek-official', 'model': 'deepseek-v4.1-flash',
            'contextWindow': 262144, 'maxTokens': 32768,
        }}}},
        {'type': 'assistant/message', 'time': now_s - 2, 'seq': 2, 'data': {
            'usage': {'inputTokens': 26214, 'outputTokens': 500, 'cacheReadTokens': 0},
        }},
    ]) + '\n'
    dsh_file.write_bytes(zstd.compress(dsh_lines.encode('utf-8')))
    dsh_ad = LA.Adapter('dsh', 'DSH', ('dsh.exe',), '.dsh', root=dsh_root,
                        sessions_subdir='sessions', session_glob='*/*/session.v4.jsonl.zstd', zstd_sessions=True)
    st = LA.SessionState(dsh_ad, dsh_file, 'proj', 'sid1')
    st.read_new()
    snap = st.snapshot(now_s, running=True)
    assert snap['context_window'] == 262144
    assert snap['context_window_source'] == 'log'
    assert snap['context_ratio'] == pytest.approx(26214 / 262144, rel=1e-4)


def test_bench_core_env_roots_no_fake_defaults_and_rank_protection(tmp_path, monkeypatch):
    codex_dir = tmp_path / 'custom-codex'
    codex_dir.mkdir()
    (codex_dir / 'config.toml').write_text(
        'model = "gpt-6.3-astra"\nmodel_context_window = 300000\n',
        encoding='utf-8',
    )
    claude_dir = tmp_path / 'custom-claude'
    claude_dir.mkdir()
    (claude_dir / 'settings.json').write_text(json.dumps({
        'model': 'claude-sonnet-4-6',
    }), encoding='utf-8')
    monkeypatch.setenv('CODEX_HOME', str(codex_dir))
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(claude_dir))
    monkeypatch.delenv('CLAUDE_CODE_MAX_CONTEXT_TOKENS', raising=False)
    monkeypatch.delenv('CLAUDE_CODE_MAX_OUTPUT_TOKENS', raising=False)

    assert BC.resolve_agent_data_root('codex') == codex_dir
    assert BC.resolve_agent_data_root('claude') == claude_dir

    # Claude without CLAUDE_CODE_MAX_OUTPUT_TOKENS does NOT invent 64000
    cl_snap = BC.model_snapshot('claude', with_hash=False)
    assert cl_snap['max_output_tokens'] is None
    assert cl_snap['context_window'] is None
    assert cl_snap['context_window_source'] == 'unknown'

    # Codex config window (300000, 'config') MUST NOT be overwritten by lower-rank compaction window
    cx_base = BC.model_snapshot('codex', with_hash=False)
    assert cx_base['context_window'] == 300000
    assert cx_base['context_window_source'] == 'config'
    live_snap = {
        'sources': [{'key': 'codex', 'running': True, 'main_pid': 1234}],
        'agents': [{
            'agent': 'codex', 'running': True, 'status': 'waiting', 'status_text': '等待输入',
            'model': 'gpt-6.3-astra', 'last_input_tokens': 60000,
            'context_window': 250000, 'context_window_source': 'compaction',
            'context_ratio': 60000 / 250000,
        }],
    }
    merged = BC.resolve_agent_model_state(cx_base, live_snap)
    assert merged['context_window'] == 300000
    assert merged['context_window_source'] == 'config'
    assert merged['context_ratio'] == pytest.approx(60000 / 300000, rel=1e-4)

    # Higher-rank 'log' source DOES update it
    live_snap['agents'][0]['context_window'] = 400000
    live_snap['agents'][0]['context_window_source'] = 'log'
    merged_log = BC.resolve_agent_model_state(cx_base, live_snap)
    assert merged_log['context_window'] == 400000
    assert merged_log['context_window_source'] == 'log'


# ---------------------------------------------------------------------------
# Item 2: Preserve /models metadata & fix profile overrides read/write path
# ---------------------------------------------------------------------------

def test_fetch_endpoint_models_preserves_metadata_and_profile_overrides_persist(tmp_path, monkeypatch):
    class FakeModelsHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path.endswith('/models'):
                body = json.dumps({
                    'data': [
                        {
                            'id': 'acme/real-vision-128k',
                            'context_length': 131072,
                            'max_output_tokens': 16384,
                            'architecture': {'input_modalities': ['text', 'image', 'pdf']},
                            'supported_parameters': ['tools', 'reasoning'],
                        },
                        {
                            'id': 'acme/plain-model',
                        },
                    ],
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

    server = HTTPServer(('127.0.0.1', 0), FakeModelsHandler)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        base_url = f'http://127.0.0.1:{server.server_port}/v1'
        res = PB.fetch_endpoint_models(protocol='openai', endpoint=base_url, api_key='', allow_network=False)
        assert 'acme/real-vision-128k' in res['models']
        meta = res['modelMetadata']['acme/real-vision-128k']
        assert meta['contextWindow'] == 131072
        assert meta['maxOutputTokens'] == 16384
        assert meta['inputModalities'] == ['text', 'image', 'pdf']
        assert meta['capabilities']['tools'] is True
        assert meta['capabilities']['reasoning'] is True
        assert 'acme/plain-model' not in res['modelMetadata']

        # Profile resolver enriches unknown model using real endpoint metadata
        prof = MP.resolve_profile('acme/real-vision-128k', overrides={}, endpoint_metadata=meta)
        assert prof['confidence'] == 'endpoint_metadata'
        assert prof['capabilities']['image'] == 'native'
        assert prof['capabilities']['pdf'] == 'native'
        assert prof['endpointMetadata']['contextWindow'] == 131072
    finally:
        server.shutdown()
        server.server_close()

    # Profile override read/write works EVEN WHEN AGENT_BENCH_HOME is unset,
    # and persists across BenchBackendState restart on the same persistent store!
    monkeypatch.delenv('AGENT_BENCH_HOME', raising=False)
    monkeypatch.setenv('AGENT_BENCH_HOME', '')
    store_home = tmp_path / 'installed-home'
    monkeypatch.setattr(BC, 'APP_HOME', store_home)

    state1 = BS.BenchBackendState(use_live_host=False, installed=True, auto_weather=False, allow_geo_sync=False)
    try:
        client1 = TestClient(BS.create_app(state1))
        r_save = client1.post(
            '/api/fingerprint/profiles/override',
            headers={'X-Bench-Fingerprint': '1'},
            json={'profileId': 'claude-5.5-family', 'capabilities': {'audio': 'native'}, 'disabledProbes': ['pdf']},
        )
        assert r_save.status_code == 200
        r_get = client1.get('/api/fingerprint/profiles', params={'model': 'claude-opus-5.5'})
        assert r_get.status_code == 200
        rec1 = r_get.json()['recommendation']
        assert rec1['profile']['userOverrideApplied'] is True
        assert rec1['profile']['capabilities']['audio'] == 'native'
        assert 'pdf' not in rec1['multimodalProbes']

        # Planner uses the exact same overrides_path_for(owner)
        plan = FP.prepare(state1.model_identifier, {
            'mode': 'http', 'protocol': 'openai', 'model': 'claude-opus-5.5',
            'preset': 'standard', 'endpoint': 'http://127.0.0.1:9999/v1',
        }, live=False)
        assert plan.public['design']['mediaClaims']['audio'] == 'native'
        assert 'pdf' not in plan.public['design']['media']
    finally:
        state1.stop()

    # Restart a brand-new backend state pointing at the same home -> override MUST still be loaded!
    state2 = BS.BenchBackendState(use_live_host=False, installed=True, auto_weather=False, allow_geo_sync=False)
    try:
        client2 = TestClient(BS.create_app(state2))
        r_get2 = client2.get('/api/fingerprint/profiles', params={'model': 'claude-opus-5.5'})
        assert r_get2.status_code == 200
        rec2 = r_get2.json()['recommendation']
        assert rec2['profile']['userOverrideApplied'] is True
        assert rec2['profile']['capabilities']['audio'] == 'native'
    finally:
        state2.stop()


# ---------------------------------------------------------------------------
# Item 3: Alias label, CLI estimated TPS, dynamic speed gauge & sparkline
# ---------------------------------------------------------------------------

def test_display_honesty_alias_cli_tps_speed_peak_and_js_contracts(monkeypatch):
    # 1) Never infer batch 1214 from unverified alias 'deepseek-flash'
    assert PR.model_name('deepseek-flash') == 'DeepSeek Flash'
    assert PR.model_name('DeepSeek-Flash') == 'DeepSeek Flash'
    assert '1214' not in PR.model_name('deepseek-flash')

    # 2) CLI probe with completionTokensEstimated=True MUST NOT fabricate TPS
    def fake_cli_call(*args, **kwargs):
        return {
            'text': 'OK',
            'reasoningText': '',
            'responseModel': 'test-model',
            'systemFingerprint': 'cli:ollama',
            'promptTokens': 10,
            'promptTokensEstimated': True,
            'completionTokens': 4,
            'completionTokensEstimated': True,
            'cacheReadTokens': None,
            'reasoningTokens': None,
            'elapsedMs': 200.0,
        }

    monkeypatch.setattr(PB, '_cli_call', fake_cli_call)
    suite = PB.run_probe_suite(
        mode='cli', suite='quick', cli_agent='ollama', model='qwen3:8b',
        runs=1, allow_network=True,
    )
    assert suite['tps'] is None

    # 3) Desktop overview speed honestly sets estimated=True
    now_s = time.time()
    ov = AO.build_desktop_overview(
        {'key': 'codex', 'label': 'Codex', 'running': True},
        [{'agent': 'codex', 'id': 'codex:1', 'session_id': '1', 'running': True, 'journal': True,
          'last_event_at': now_s - 2, 'model_last_tps': 45.0, 'model_tps': 42.0}],
        '24h', now_s,
    )
    assert ov['speed']['available'] is True
    assert ov['speed']['estimated'] is True

    # 4) Web niceSpeedMax scales cleanly above 200 tok/s (verified via Node)
    node_code = (
        "const fs=require('fs'); global.window={}; "
        "eval(fs.readFileSync('web/gauges.js','utf8')); "
        "const f=window.BenchGauges.niceSpeedMax; "
        "console.log(JSON.stringify([f(0),f(120),f(200),f(201),f(350),f(620),f(1200)]));"
    )
    proc = subprocess.run(['node', '-e', node_code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert json.loads(proc.stdout.strip()) == [200, 200, 200, 400, 400, 800, 2000]

    # 5) Frontend sparkForReport no longer invents 50% / independent*16 / floor 15, and D2 N12 shows 3 次
    wb_js = (ROOT / 'web' / 'fingerprint-workbench.js').read_text(encoding='utf-8')
    assert "id:'d2grid',name:'10×10 数列质量',code:'N12',lim:'3 次'" in wb_js
    assert 'independent*16' not in wb_js
    assert 'Math.max(15,pct)' not in wb_js
    app_js = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
    assert 'context_window_source' in app_js
    assert 'contextWindowSource' in app_js


# ---------------------------------------------------------------------------
# Item 4: Remove hardcoded 1M / 384K quota gate in built-in runner
# ---------------------------------------------------------------------------

def test_builtin_runner_respects_real_model_settings_without_1m_gate(tmp_path, monkeypatch):
    claude_home = tmp_path / 'claude_home'
    claude_home.mkdir()
    (claude_home / 'settings.json').write_text(json.dumps({
        'model': 'claude-sonnet-4-6',
        'effortLevel': 'medium',
        'env': {
            'ANTHROPIC_MODEL': 'claude-sonnet-4-6',
            'CLAUDE_CODE_MAX_CONTEXT_TOKENS': '200000',
            'CLAUDE_CODE_MAX_OUTPUT_TOKENS': '16384',
        },
    }), encoding='utf-8')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(claude_home))

    fake_exe = tmp_path / 'claude.exe'
    fake_exe.write_bytes(b'MZ' + b'\x00' * 64)
    monkeypatch.setattr(BC, 'paths', lambda agent: (fake_exe, claude_home))

    snap = BC.model_snapshot('claude', with_hash=False)
    assert snap['request_model'] == 'claude-sonnet-4-6'
    assert snap['context_window'] == 200000
    assert snap['max_output_tokens'] == 16384
    assert snap['reasoning_effort'] == 'medium'

    class DummyRelay:
        base = 'http://127.0.0.1:41234/v1'
        token = 'tok-123'

    out_cfg = tmp_path / 'run_cfg'
    BC.prepare_config('claude', out_cfg, DummyRelay(), model_info=snap)
    written = json.loads((out_cfg / 'settings.json').read_text(encoding='utf-8'))
    assert written['model'] == 'claude-sonnet-4-6'
    assert written['effortLevel'] == 'medium'
    assert written['env']['CLAUDE_CODE_MAX_CONTEXT_TOKENS'] == '200000'
    assert written['env']['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] == '16384'

    # command_for uses real configured model/effort/autocompact (not 1000000 / max / deepseek-v4.1-flash)
    prompt_file = tmp_path / 'prompt.txt'
    prompt_file.write_text('hello', encoding='utf-8')
    monkeypatch.setattr(
        BC, 'resolve_agent_invocation',
        lambda agent, ch, **kw: BC.ResolvedInvocation(
            agent_id=agent, channel=ch, target=str(fake_exe), executable=str(fake_exe),
        ),
    )
    monkeypatch.setattr(BC, '_unified_installation', lambda agent: None)
    args, env = BC.command_for('claude', out_cfg, prompt_file, 'sess-1', False)
    assert '--model' in args and args[args.index('--model') + 1] == 'claude-sonnet-4-6'
    assert '--effort' in args and args[args.index('--effort') + 1] == 'medium'
    assert '--autocompact' in args and args[args.index('--autocompact') + 1] == '200000'
    assert '1000000' not in args

    # UsageRelay pins expected_model instead of hardcoded global MODEL
    relay = BC.UsageRelay('k', 'sess-1', 'claude', expected_model='claude-sonnet-4-6')
    try:
        assert relay.expected_model == 'claude-sonnet-4-6'
    finally:
        relay.close()

    # Runner._one source no longer contains the hardcoded 1M / 384K RuntimeError gate
    bc_src = (APP / 'bench_core.py').read_text(encoding='utf-8')
    assert '上下文须为 1M' not in bc_src
