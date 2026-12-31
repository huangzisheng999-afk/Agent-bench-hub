"""Comprehensive tests for L0 passive fingerprint/degradation & L1 HTTP/CLI active probes."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
import threading

from fastapi.testclient import TestClient

DEMO = Path(__file__).resolve().parent
APP = DEMO / 'app'
for p in (str(DEMO), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)

from backend_server import BenchBackendState, create_app
from degradation_detector import (
    CusumDetector,
    PageHinkleyDetector,
    evaluate_session_degradation,
)
from probe_runner import (
    _extract_last_int,
    _generate_dynamic_tasks,
    _score_json_task,
    jensen_shannon_divergence,
    run_probe_suite,
)


def test_page_hinkley_and_cusum_detect_downward_drift_without_false_positive():
    steady = [84.0, 82.5, 85.1, 83.4, 84.8, 83.2, 84.5, 82.9]
    dropped = [88.0, 86.0, 85.0, 84.0, 62.0, 48.0, 42.0, 38.0, 35.0, 34.0]

    ph = PageHinkleyDetector(delta=0.05, threshold=0.45, min_samples=6, direction='down')
    assert ph.evaluate(steady)['drifted'] is False
    res_drop = ph.evaluate(dropped)
    assert res_drop['drifted'] is True
    assert res_drop['changeIndex'] is not None

    # Short series must report insufficient, never false positive
    assert ph.evaluate([90.0, 40.0, 30.0])['status'] == 'insufficient'

    cu = CusumDetector(slack=0.5, threshold=3.5, min_samples=5)
    assert cu.evaluate(steady)['status'] == 'stable'
    cu_drop = cu.evaluate(dropped, baseline_mean=86.0, baseline_std=2.5)
    assert cu_drop['status'] == 'drifted'
    assert cu_drop['direction'] == 'down'


def test_l0_degradation_detector_catches_loop_reasoning_collapse_and_mismatch():
    bad_session = {
        'agent': 'codex',
        'model': 'gpt-4o-mini-fallback',
        'effort': 'high',
        'turns': 6,
        'tool_calls': 22,
        'tool_successes': 14,
        'tool_failures': 8,
        'repeat_calls': 7,
        'api_errors': 2,
        'input_tokens': 120000,
        'output_tokens': 240,
        'cached_tokens': 0,
        'context_ratio': 0.35,
        'model_tps': 38.0,
        'speed_series': [[i, v] for i, v in enumerate([95, 92, 90, 72, 54, 42, 38, 35])],
        'events': [
            {'kind': 'tool_end', 'tool': 'Edit', 'status': 'error', 'text': 'invalid JSON argument'},
            {'kind': 'tool_end', 'tool': 'Edit', 'status': 'error', 'text': 'patch failed schema mismatch'},
            {'kind': 'tool_end', 'tool': 'Edit', 'status': 'error', 'text': 'invalid JSON argument'},
        ],
    }
    res = evaluate_session_degradation(
        bad_session,
        baseline={'tpsMedian': 90.0, 'tpsStd': 4.0, 'cacheHitRate': 0.65, 'outputPerTurn': 400.0},
        declared_model='gpt-6-luna',
    )
    assert res['riskLevel'] == 'degraded'
    assert res['riskScore'] >= 45
    assert any('模型标识不同' in e for e in res['evidence'])
    assert not any('思考块缺失' in e for e in res['evidence'])
    assert any('工具循环' in e for e in res['evidence'])

    # Tiny session must not falsely claim degradation
    tiny = {'agent': 'codex', 'model': 'gpt-6-luna', 'turns': 1, 'tool_calls': 1, 'tool_successes': 1}
    res_tiny = evaluate_session_degradation(tiny, declared_model='gpt-6-luna')
    assert res_tiny['riskLevel'] == 'insufficient'


def test_jsd_and_dynamic_deterministic_scoring():
    p = {'en_num:7': 0.6, 'en_num:13': 0.4}
    q_same = {'en_num:7': 0.6, 'en_num:13': 0.4}
    q_diff = {'en_num:4': 0.5, 'en_num:19': 0.5}
    assert jensen_shannon_divergence(p, q_same) == 0.0
    assert jensen_shannon_divergence(p, q_diff) == 1.0

    tasks = _generate_dynamic_tasks(123456)
    ok, _ = _score_json_task(json.dumps(tasks['json']['expected']), tasks['json']['expected'])
    assert ok is True
    bad_fence, _ = _score_json_task('```json\n' + json.dumps(tasks['json']['expected']) + '\n```', tasks['json']['expected'])
    assert bad_fence is False
    assert _extract_last_int('Result is 42.') == 42


def test_l1_http_probe_against_real_local_loopback_mock_server():
    """Spin up an ephemeral local loopback OpenAI-compatible mock server (no external network)."""
    seen_auth: list[str] = []
    call_count = {'cache': 0}

    answers = {v['prompt']: (v['expected'] if k == 'needle' else json.dumps(v['expected'])) for k,v in _generate_dynamic_tasks(98765).items()}
    class MockHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            seen_auth.append(self.headers.get('Authorization', ''))
            n = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            msgs = body.get('messages') or []
            user_prompt = msgs[-1].get('content', '') if msgs else ''
            has_sys = any(m.get('role') == 'system' for m in msgs)

            text = 'OK'
            cache_read = 0
            if has_sys:
                call_count['cache'] += 1
                if call_count['cache'] in (2,4):
                    cache_read = 960
            elif '1 and 20' in user_prompt or '1 到 20' in user_prompt:
                text = '7'
            elif 'common English noun' in user_prompt:
                text = 'river'
            elif user_prompt in answers:
                text = answers[user_prompt]

            reasoning_toks = 320 if body.get('reasoning_effort') == 'high' else 15
            resp = {
                'model': body.get('model', 'mock-gpt-6'),
                'system_fingerprint': 'fp_loopback_test_01',
                'choices': [{'message': {'role': 'assistant', 'content': text}}],
                'usage': {
                    'prompt_tokens': 5000 if has_sys else 24 if 'quick brown fox' in user_prompt else (38 if '敏捷的棕色狐狸' in user_prompt else 31),
                    'completion_tokens': 16 + reasoning_toks,
                    'prompt_tokens_details': {'cached_tokens': cache_read},
                    'completion_tokens_details': {'reasoning_tokens': reasoning_toks},
                },
            }
            raw = json.dumps(resp).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = HTTPServer(('127.0.0.1', 0), MockHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        secret = 'sk-test-secret-do-not-leak-9999'
        res = run_probe_suite(
            mode='http',
            suite='full',
            protocol='openai',
            endpoint=f'http://127.0.0.1:{port}/v1/chat/completions',
            api_key=secret,
            model='mock-gpt-6',
            runs=2,
            seed=98765,
            allow_network=False,  # loopback allowed in unit test
        )
        assert res['simulated'] is False
        assert res['authenticity'] == 'unassessed'
        assert res['overallScore'] >= 90
        assert 'cacheVerified' not in res and 'cacheExperiment' not in res
        assert res['tokenizerVector'] == [24, 38, 31]
        assert secret not in json.dumps(res)
        assert any(secret in a for a in seen_auth)
    finally:
        server.shutdown()
        server.server_close()



def test_backend_fingerprint_routes_and_monitor_health_integration():
    state = BenchBackendState(
        use_live_host=False,
        initial_season='spring',
        initial_weather='snowy',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    api = create_app(state)
    try:
        with TestClient(api) as client:
            boot = client.get('/api/bootstrap').json()
            assert 'fingerprint' in boot
            assert boot['fingerprint']['summary']['totalAgents'] == boot['models']['counts']['all']
            assert boot['fingerprint']['summary']['totalAgents'] >= 13
            assert len(boot['fingerprint']['probeRuns']) >= 2
            assert 'degradation' in boot['monitor']['view']

            # Demo degraded state surfaces in Monitor Health
            deg_mon = client.post('/api/demo/state', json={'state': 'degraded'}).json()
            assert deg_mon['view']['degradation']['riskLevel'] == 'degraded'

            # Missing custom header is rejected with 403
            r_forbid = client.post('/api/fingerprint/probe', json={'mode': 'cli'})
            assert r_forbid.status_code == 403

            # Manual offline CLI probe succeeds and saves baseline in isolated dir
            r_probe = client.post(
                '/api/fingerprint/probe',
                headers={'X-Bench-Fingerprint': '1'},
                json={
                    'mode': 'cli',
                    'suite': 'full',
                    'cliAgent': 'codex',
                    'model': 'gpt-6-luna',
                    'runs': 2,
                    'simulateScenario': 'verified',
                },
            )
            assert r_probe.status_code == 200
            run_obj = r_probe.json()['run']
            assert run_obj['simulated'] is True
            assert run_obj['authenticity'] == 'unassessed'

            r_base = client.post(
                '/api/fingerprint/baseline',
                headers={'X-Bench-Fingerprint': '1'},
                json={'runId': run_obj['id']},
            )
            assert r_base.status_code == 200
            assert r_base.json()['baseline']['runId'] == run_obj['id']
    finally:
        state.stop()


def test_bundled_reference_banks_integrity():
    import hashlib
    import model_identifier as MI

    pamela_bytes = MI.PAMELA_BANK_PATH.read_bytes()
    assert hashlib.sha256(pamela_bytes).hexdigest() == '51f3f63cbcfb56b151055d2d10e36a9cc2f0644cc68b580784853d68951fa866'
    pamela = json.loads(pamela_bytes.decode('utf-8'))
    assert len(pamela['models']) == 161
    assert len(pamela['cells']) == 8

    tok = json.loads(MI.TOKENIZER_BANK_PATH.read_text(encoding='utf-8'))
    assert len(tok['classes']) == 62
    assert len(tok['probes']) == 72
    assert tok['source']['candidates'] == 280


def test_loopback_blind_identification_swap_and_match(tmp_path):
    """Real loopback HTTP server test: catches Claude->Qwen swap & verifies genuine Claude Opus 4.6."""
    import model_identifier as MI

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom-bank.json',
        runs_store_path=tmp_path / 'ident-runs.json',
    )
    pamela_models = ident.pamela['models']
    tok_probes_by_text = {p['text']: idx for idx, p in enumerate(ident.tok_bank.probes)}
    tok_class_map = {c['id']: c for c in ident.tok_bank.classes}
    prompt_to_cell = {p['prompt']: p['id'] for p in MI.PAMELA_PROBES}

    behavior = {'mode': 'swap', 'calls': 0, 'baseline_calls': 0, 'cell_calls': {}, 'lock': threading.Lock()}

    class _IdentMockHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(length).decode('utf-8'))
            msgs = body.get('messages') or []
            user_text = msgs[-1].get('content', '') if msgs else ''
            with behavior['lock']:
                behavior['calls'] += 1

            # Dubias tokenizer wrapper probe
            if user_text.startswith('Reply with OK.\n<<<\n') and user_text.endswith('\n>>>'):
                inner = user_text[len('Reply with OK.\n<<<\n'):-len('\n>>>')]
                if not inner:
                    with behavior['lock']:
                        behavior['baseline_calls'] += 1
                        bc = behavior['baseline_calls']
                    pt = 16 + (3 if behavior['mode'] == 'swap' and bc > 1 else 0)
                else:
                    j = tok_probes_by_text[inner]
                    if behavior['mode'] == 'swap':
                        pt = 16 + int(tok_class_map['qwen3.5']['counts'][j])
                    else:
                        col = sorted(int(c['counts'][j]) for c in ident.tok_bank.classes)
                        pt = 16 + int(col[len(col) // 2] * 1.24) + 4 + (j % 3)
                reply = 'OK'
                resp_model = 'claude-opus-4-6'
            else:
                # Pamela 8-cell behavioral prompt
                cid = prompt_to_cell[user_text]
                true_id = 'qwen/qwen3.5-35b-a3b' if behavior['mode'] == 'swap' else 'anthropic/claude-opus-4.6'
                counts = pamela_models[true_id][cid]['counts']
                pool = []
                for w, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
                    pool.extend([w] * int(c))
                with behavior['lock']:
                    k = behavior['cell_calls'].get(cid, 0)
                    behavior['cell_calls'][cid] = k + 1
                reply = pool[(k * max(1, len(pool) // 5)) % len(pool)]
                pt = 24
                resp_model = 'claude-opus-4-6'

            out = json.dumps({
                'id': 'chatcmpl-ident-test',
                'model': resp_model,
                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': reply}}],
                'usage': {'prompt_tokens': pt, 'completion_tokens': 2},
            }).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = ThreadingHTTPServer(('127.0.0.1', 0), _IdentMockHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    secret_key = 'sk-ident-secret-never-leak-7777'
    try:
        # 1. Relay secretly swaps Claude Opus 4.6 -> Qwen 3.5 35B A3B
        res_swap = ident.run_identification(
            {
                'mode': 'http',
                'profile': 'quick',
                'protocol': 'openai',
                'endpoint': f'http://127.0.0.1:{port}/v1/chat/completions',
                'apiKey': secret_key,
                'model': 'anthropic/claude-opus-4.6',
                'includeTokenizer': True,
            },
            allow_network=False,  # loopback allowed in unit tests
        )
        assert res_swap['simulated'] is False
        assert res_swap['verdict'] == 'SUSPECTED_SWAP'
        assert res_swap['topMatches'][0]['model'] == 'qwen/qwen3.5-35b-a3b'
        assert res_swap['tokenizer']['supported'] is True
        assert res_swap['tokenizer']['verdict']['top']['id'] == 'qwen3.5'
        assert res_swap['tokenizer']['verdict']['claim']['status'] == 'inconsistent'
        assert res_swap['tokenizer']['baselineDrift'] is True
        assert secret_key not in json.dumps(res_swap)
        assert secret_key not in (tmp_path / 'ident-runs.json').read_text(encoding='utf-8')

        # 2. Genuine Claude Opus 4.6 matches claimed model + closed-source tokenizer
        behavior['mode'] = 'genuine'
        behavior['baseline_calls'] = 0
        behavior['cell_calls'].clear()
        res_ok = ident.run_identification(
            {
                'mode': 'http',
                'profile': 'quick',
                'protocol': 'openai',
                'endpoint': f'http://127.0.0.1:{port}/v1/chat/completions',
                'apiKey': secret_key,
                'model': 'anthropic/claude-opus-4.6',
                'includeTokenizer': True,
            },
            allow_network=False,
        )
        assert res_ok['verdict'] == 'MATCHED_CLAIMED'
        assert res_ok['topMatches'][0]['model'] == 'anthropic/claude-opus-4.6'
        assert res_ok['tokenizer']['verdict']['claim']['status'] == 'consistent'
        assert res_ok['tokenizer']['baselineDrift'] is False
    finally:
        server.shutdown()
        server.server_close()



def test_backend_identification_open_set_enrollment_and_guard(tmp_path, monkeypatch):
    """End-to-end API test: guard -> open-set rejection -> custom enrollment -> re-ID Top-1 -> delete."""
    from fastapi.testclient import TestClient
    from backend_server import BenchBackendState, create_app

    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'bench-home'))
    state = BenchBackendState(
        use_live_host=False,
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    api = create_app(state)
    try:
        with TestClient(api) as client:
            # Missing header rejected
            assert client.post('/api/fingerprint/identify', json={'mode': 'http'}).status_code == 403
            assert client.post('/api/fingerprint/bank/enroll', json={'runId': 'x'}).status_code == 403

            # Bank browsing
            bank = client.get('/api/fingerprint/bank?q=claude-opus-4.6').json()
            assert bank['summary']['pamelaModels'] == 161
            assert bank['summary']['tokenizerCandidates'] == 280
            assert any(item['id'] == 'anthropic/claude-opus-4.6' for item in bank['items'])

            # Unenrolled model triggers open-set rejection
            r1 = client.post(
                '/api/fingerprint/identify',
                headers={'X-Bench-Fingerprint': '1'},
                json={
                    'mode': 'http',
                    'profile': 'standard',
                    'model': 'gpt-6-luna',
                    'simScenario': 'unenrolled_new',
                },
            )
            assert r1.status_code == 200
            run1 = r1.json()['run']
            assert run1['verdict'] == 'UNENROLLED_MODEL'
            assert run1['openSetRejected'] is True

            # One-click official enrollment
            re_enr = client.post(
                '/api/fingerprint/bank/enroll',
                headers={'X-Bench-Fingerprint': '1'},
                json={'runId': run1['id'], 'modelId': 'gpt-6-luna'},
            )
            assert re_enr.status_code == 200
            enrolled_id = re_enr.json()['enrolled']['id']
            assert enrolled_id == 'openai/gpt-6-luna'
            assert re_enr.json()['overview']['identification']['bank']['customModels'] == 1

            # Re-run blind scan -> immediately matches newly enrolled model as Top-1!
            r2 = client.post(
                '/api/fingerprint/identify',
                headers={'X-Bench-Fingerprint': '1'},
                json={
                    'mode': 'http',
                    'profile': 'standard',
                    'model': 'gpt-6-luna',
                    'simScenario': 'unenrolled_new',
                },
            )
            assert r2.status_code == 200
            run2 = r2.json()['run']
            # Same-channel enrollment cannot independently confirm the model.
            assert run2['verdict'] == 'WATCH_DRIFT'
            assert run2['referenceSource'] == '本机参考'
            assert run2['checks'][1]['value'] != '本批相容'
            assert run2['topMatches'][0]['model'] == 'openai/gpt-6-luna'
            assert run2['topMatches'][0]['source'] == 'custom'
            assert run2['topMatches'][0]['meanJsd'] == 0.0

            # Deleting built-in model is blocked; deleting custom model succeeds
            assert client.delete(
                '/api/fingerprint/bank/anthropic/claude-opus-4.6',
                headers={'X-Bench-Fingerprint': '1'},
            ).status_code == 404
            r_del = client.delete(
                f'/api/fingerprint/bank/{enrolled_id}',
                headers={'X-Bench-Fingerprint': '1'},
            )
            assert r_del.status_code == 200
            assert r_del.json()['overview']['identification']['bank']['customModels'] == 0
    finally:
        state.stop()


def test_cli_eta_finish_clock_progress_and_cancel():
    """Verify ETA/finish clock calculation, progress callbacks, and cancel_event interruption."""
    import model_identifier as MI
    import probe_runner as PB

    eta_p = PB.estimate_probe_eta(mode='cli', suite='full', runs=1, cli_agent='codex')
    assert eta_p['totalSteps'] == 22
    assert eta_p['minSec'] < eta_p['maxSec']
    assert re.fullmatch(r'\d{2}:\d{2}:\d{2}', eta_p['estimatedFinishClock'])

    eta_i = MI.estimate_ident_eta(mode='cli', profile='quick', include_tokenizer=False, cli_agent='codex')
    assert eta_i['totalSteps'] == 20
    assert re.fullmatch(r'\d{2}:\d{2}:\d{2}', eta_i['estimatedFinishClock'])
    eta_d = MI.estimate_ident_eta(mode='cli', engine='dubias', include_tokenizer=False, cli_agent='dsh')
    assert eta_d['totalSteps'] == 3

    # Progress callback receives monotonic steps up to total
    seen: list[tuple[int, int]] = []
    res = PB.run_probe_suite(
        mode='cli',
        suite='quick',
        cli_agent='codex',
        model='gpt-6-luna',
        runs=1,
        allow_network=False,
        simulate_scenario='verified',
        on_progress=lambda d, t, _s: seen.append((d, t)),
    )
    assert res['overallScore'] >= 80
    assert seen and seen[-1][0] == seen[-1][1]

    # Cancel event interrupts cleanly
    cancel = threading.Event()
    cancel.set()
    try:
        PB.run_probe_suite(
            mode='cli',
            suite='quick',
            cli_agent='codex',
            model='gpt-6-luna',
            runs=1,
            allow_network=False,
            simulate_scenario='verified',
            cancel_event=cancel,
        )
        assert False, 'Expected RuntimeError on cancelled probe'
    except RuntimeError as exc:
        assert '取消' in str(exc)


def test_desktop_harvest_paste_and_local_journal_scanning(tmp_path):
    """Test DesktopHarvestManager parsing, real JSONL journal auto-harvest + dedup, and 161-model scoring."""
    import desktop_probe as DP
    import model_identifier as MI

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom.json',
        runs_store_path=tmp_path / 'runs.json',
    )
    mgr = DP.DesktopHarvestManager(ident)
    snap = mgr.reset(client='antigravity', profile='quick', claimed_model='anthropic/claude-opus-4.6')
    code = snap['sessionCode']

    # Build a real local JSONL journal mimicking Antigravity/WorkBuddy session logs
    ref = ident.pamela['models']['anthropic/claude-opus-4.6']
    answers_json = {}
    for cid in snap['promptPack']['cellIds']:
        top_w = sorted(ref[cid]['counts'].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        answers_json[cid] = [top_w] * 5

    journal = tmp_path / 'transcript.jsonl'
    lines = [
        json.dumps({'role': 'user', 'content': f'[BENCH-FP:{code}] please answer'}),
        json.dumps({'role': 'assistant', 'content': f'```json\n{json.dumps(answers_json, ensure_ascii=False)}\n```'}),
    ]
    journal.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    live_snap = {'agents': [{'agent': 'antigravity', 'journal': str(journal)}]}
    h1 = mgr.harvest_logs(live_snapshot=live_snap, client='antigravity', allow_live_host=True)
    assert h1['newTurns'] == 1
    assert h1['added'] == 20
    assert h1['run'] is not None
    assert h1['run']['topMatches'][0]['model'] == 'anthropic/claude-opus-4.6'
    assert h1['run']['verdict'] == 'MATCHED_CLAIMED'

    # Second harvest deduplicates the same turn
    h2 = mgr.harvest_logs(live_snapshot=live_snap, client='antigravity', allow_live_host=True)
    assert h2['newTurns'] == 0
    assert h2['added'] == 0

    # Paste mode also parses numbered / labeled text cleanly
    p_res = mgr.ingest_paste(
        text='1. animal-random|en: dog\n2. word-random|en: serendipity\n3. animal-random|ru: кот\n4. animal-random|ar: أسد',
        client='generic',
    )
    assert p_res['added'] == 4
    assert p_res['parsedCells'] == 4


def test_local_loopback_proxy_streaming_and_json_telemetry():
    """Real 127.0.0.1 loopback proxy forwarding JSON & SSE streaming without leaking API keys."""
    import urllib.request
    import local_proxy as LP

    class _UpstreamHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(length).decode('utf-8'))
            if body.get('stream'):
                sse = (
                    'data: {"id":"cmpl-1","model":"qwen3.5-plus","system_fingerprint":"fp_qwen_1","choices":[{"delta":{"content":"Hi"}}]}\n\n'
                    'data: {"id":"cmpl-1","model":"qwen3.5-plus","usage":{"prompt_tokens":2400,"completion_tokens":12,"prompt_tokens_details":{"cached_tokens":0}}}\n\n'
                    'data: [DONE]\n\n'
                ).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('x-oneapi-channel', 'ch-test-9')
                self.send_header('Content-Length', str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)
            else:
                out = json.dumps({
                    'id': 'cmpl-2',
                    'model': 'gpt-5.5',
                    'system_fingerprint': 'fp_oai_2',
                    'choices': [{'message': {'role': 'assistant', 'content': 'OK'}}],
                    'usage': {'prompt_tokens': 1800, 'completion_tokens': 8, 'prompt_tokens_details': {'cached_tokens': 1200}},
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('x-codex-turn-state', 'sticky-ok')
                self.send_header('Content-Length', str(len(out)))
                self.end_headers()
                self.wfile.write(out)

    upstream = ThreadingHTTPServer(('127.0.0.1', 0), _UpstreamHandler)
    up_port = upstream.server_address[1]
    threading.Thread(target=upstream.serve_forever, daemon=True).start()

    proxy = LP.LocalObservationProxy(allow_external=False)
    secret = 'sk-proxy-secret-never-store-999'
    try:
        st = proxy.start(upstream_url=f'http://127.0.0.1:{up_port}', port=0)
        assert st['running'] is True
        assert st['listenUrl'].startswith('http://127.0.0.1:')

        # 1. SSE streaming request claiming claude-opus-4-6 while upstream responds qwen3.5-plus
        req1 = urllib.request.Request(
            f'{st["listenUrl"]}/v1/chat/completions',
            data=json.dumps({'model': 'claude-opus-4-6', 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]}).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {secret}'},
            method='POST',
        )
        with urllib.request.urlopen(req1, timeout=10) as r1:
            raw_sse = r1.read().decode('utf-8')
            assert 'data: [DONE]' in raw_sse

        # 2. Non-streaming JSON request matching gpt-5.5 with cached_tokens
        req2 = urllib.request.Request(
            f'{st["listenUrl"]}/v1/chat/completions',
            data=json.dumps({'model': 'gpt-5.5', 'stream': False, 'messages': [{'role': 'user', 'content': 'ok'}]}).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {secret}'},
            method='POST',
        )
        with urllib.request.urlopen(req2, timeout=10) as r2:
            raw_json = json.loads(r2.read().decode('utf-8'))
            assert raw_json['model'] == 'gpt-5.5'

        final = proxy.status()
        assert final['totalRequests'] == 2
        assert final['mismatchCount'] == 1
        assert any('不一致' in a for a in final['alerts'])
        assert secret not in json.dumps(final)
        # Verify SSE event captured usage, gateway header & mismatch
        sse_ev = next(e for e in final['events'] if e['streamed'])
        assert sse_ev['responseModel'] == 'qwen3.5-plus'
        assert sse_ev['modelMismatch'] is True
        assert sse_ev['promptTokens'] == 2400
        assert sse_ev['notableHeaders'].get('x-oneapi-channel') == 'ch-test-9'
    finally:
        proxy.stop()
        upstream.shutdown()
        upstream.server_close()


def test_stdio_mcp_jsonrpc_attribution_tools(tmp_path):
    """Test pure-stdlib JSON-RPC 2.0 MCP tool dispatch for desktop in-session self-attribution."""
    import bench_fingerprint_mcp as MCP
    import model_identifier as MI

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom.json',
        runs_store_path=tmp_path / 'runs.json',
    )
    init = MCP.handle_rpc_request({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'}, identifier=ident)
    assert init['result']['serverInfo']['name'] == 'agent-bench-fingerprint'

    tools = MCP.handle_rpc_request({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}, identifier=ident)
    names = [t['name'] for t in tools['result']['tools']]
    assert {'get_pamela_probes', 'identify_from_samples', 'search_fingerprint_bank'} <= set(names)

    probes_resp = MCP.handle_rpc_request(
        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'get_pamela_probes', 'arguments': {'profile': 'quick'}}},
        identifier=ident,
    )
    probes_data = json.loads(probes_resp['result']['content'][0]['text'])
    assert probes_data['cells'] == 4

    # Feed real Qwen 3.5 counts while claiming Claude Opus 4.6 -> MCP returns SUSPECTED_SWAP
    qwen_ref = ident.pamela['models']['qwen/qwen3.5-35b-a3b']
    samples = {p['id']: qwen_ref[p['id']]['counts'] for p in probes_data['probes']}
    id_resp = MCP.handle_rpc_request(
        {
            'jsonrpc': '2.0',
            'id': 4,
            'method': 'tools/call',
            'params': {'name': 'identify_from_samples', 'arguments': {'samples': samples, 'claimed_model': 'anthropic/claude-opus-4.6'}},
        },
        identifier=ident,
    )
    id_data = json.loads(id_resp['result']['content'][0]['text'])
    assert id_data['verdict'] == 'SUSPECTED_SWAP'
    assert id_data['topMatches'][0]['model'] == 'qwen/qwen3.5-35b-a3b'


def test_dubias_v2_bank_ds1214_holdouts_and_anti_spoof():
    """Verify bundled shared_detector.bin integrity, ds1214 vs 1017 holdout accuracy, and anti-spoof rejection."""
    import hashlib
    import dubias_detector as DD

    bin_bytes = DD.SHARED_DETECTOR_PATH.read_bytes()
    assert len(bin_bytes) == 13127708
    assert hashlib.sha256(bin_bytes).hexdigest() == '3910a6041914fdcee18b55bbd7e210a1d59164087365d81e934023549a8b0a82'

    det = DD.DubiasDetector()
    assert len(det.model_ids) == 89
    assert 'deepseek-v4.1-flash-1214' in det.model_ids
    assert 'deepseek-v4.1-flash-1017' in det.model_ids
    assert 'gpt-6.3-astra' in det.model_ids
    assert 'claude-opus-5.6' in det.model_ids
    assert 'gemini-helium' in det.model_ids
    assert 'kimi-k3.2-flash' in det.model_ids
    assert 'mistral-5-flash' in det.model_ids
    assert DD.resolve_dubias_claim(det.model_ids, 'ds1214') == 'deepseek-v4.1-flash-1214'
    assert DD.resolve_dubias_claim(det.model_ids, 'deepseek-flash') == 'deepseek-v4.1-flash-1214'

    demo = json.loads((DEMO / 'app' / 'data' / 'dubias_demo_samples.json').read_text(encoding='utf-8'))
    for target_id in ('deepseek-v4.1-flash-1214', 'deepseek-v4.1-flash-1017', 'gpt-6.3-astra', 'gemini-4-neon'):
        res = det.analyze_outputs(demo[target_id]['outputs'])
        assert res['decision'] == 'scored'
        assert res['used_outputs'] == 3
        assert res['prediction'] == target_id
        assert res['results'][0]['model'] == target_id
        assert res['probability'] > 0.70

    # Synthetic sorted numbers must trigger not_model rejection
    fake_sorted = [{'text': ', '.join(str(i) for i in range(1, 211)), 'expected_count': 210} for _ in range(3)]
    fake_res = det.analyze_outputs(fake_sorted)
    assert fake_res['decision'] == 'not_model'


def test_dubias_default_shared_rerank_v2_and_fallback(tmp_path, monkeypatch):
    import dubias_detector as DD
    import model_identifier as MI
    from dubias_kernel._ranker import Ranker

    det = DD.DubiasDetector()
    art = det._ensure_loaded()
    info = det.summary()
    assert info['method'] == 'shared-rerank-v2'
    assert info['tau'] == round(float(art['calibration']['transition_tau']), 3)

    demo = json.loads((DEMO / 'app' / 'data' / 'dubias_demo_samples.json').read_text(encoding='utf-8'))
    sample = demo['deepseek-v4.1-flash-1214']['outputs']

    # Default path uses shared-rerank-v2 and matches explicit Ranker kernel
    default_res = det.analyze_outputs(sample, allow_partial=True)
    explicit_res = det.analyze_outputs(sample, allow_partial=True, kernel=Ranker(art))
    assert default_res['method'] == 'shared-rerank-v2'
    assert default_res['prediction'] == explicit_res['prediction']
    assert default_res['probability'] == explicit_res['probability']
    assert default_res['results'][:5] == explicit_res['results'][:5]

    # Explicit kernel=None keeps legacy pure-Python base ranker
    legacy_res = det.analyze_outputs(sample, allow_partial=True, kernel=None)
    assert legacy_res['method'] == 'shared-detector-v2'

    # Partial (2 replies) stays uncalibrated partial mode
    partial_res = det.analyze_outputs(sample[:2], allow_partial=True)
    assert partial_res['decision'] == 'partial'
    assert partial_res['method'] == 'shared-ranker-partial-v1'
    assert partial_res['probability'] is None

    # Desktop scoring & standard blind test default to shared-rerank-v2
    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom-bank.json',
        runs_store_path=tmp_path / 'ident-runs.json',
    )
    desktop_res = ident.score_dubias_outputs(sample, claimed_model='deepseek-v4.1-flash-1214', record=False)
    assert desktop_res['scoringMethod'] == 'shared-rerank-v2'
    blind_res = ident.run_identification(
        {'engine': 'dubias', 'mode': 'http', 'simScenario': 'ds1214_match', 'model': 'deepseek-v4.1-flash-1214'},
        record=False,
    )
    assert blind_res['scoringMethod'] == 'shared-rerank-v2'

    # Unbound calibration must never apply base tau to reranked scores; falls back safely
    masked_ids = [f'm-{i}' for i in range(len(art['model_ids']))]
    unbound_art = dict(art, model_ids=masked_ids)
    monkeypatch.setattr(det, '_ensure_loaded', lambda: unbound_art)
    assert det._ensure_kernel() is None
    fb_res = det.analyze_outputs(sample, allow_partial=True)
    assert fb_res['method'] == 'shared-detector-v2'
    assert fb_res['probability'] is None


def test_loopback_ds1214_http_and_stale_1017_detection(tmp_path):
    """Real 127.0.0.1 loopback server serving real ds1214 vs 1017 holdout replies + deepseek-v3 tokenizer."""
    import model_identifier as MI

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom-bank.json',
        runs_store_path=tmp_path / 'ident-runs.json',
    )
    demo = json.loads((DEMO / 'app' / 'data' / 'dubias_demo_samples.json').read_text(encoding='utf-8'))
    tok_probes_by_text = {p['text']: idx for idx, p in enumerate(ident.tok_bank.probes)}
    tok_class_map = {c['id']: c for c in ident.tok_bank.classes}

    state_box = {'true_model': 'deepseek-v4.1-flash-1214', 'idx': 0}

    class _Ds1214Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(length).decode('utf-8'))
            msgs = body.get('messages') or []
            user_text = msgs[-1].get('content', '') if msgs else ''

            if user_text.startswith('Reply with OK.\n<<<\n') and user_text.endswith('\n>>>'):
                inner = user_text[len('Reply with OK.\n<<<\n'):-len('\n>>>')]
                pt = 14 if not inner else 14 + int(tok_class_map['deepseek-v3']['counts'][tok_probes_by_text[inner]])
                reply = 'OK'
            else:
                outs = demo[state_box['true_model']]['outputs']
                reply = outs[state_box['idx'] % len(outs)]['text']
                state_box['idx'] += 1
                pt = 42

            out = json.dumps({
                'id': 'chatcmpl-ds1214-test',
                'model': 'deepseek-flash',
                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': reply}}],
                'usage': {'prompt_tokens': pt, 'completion_tokens': 240},
            }).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = ThreadingHTTPServer(('127.0.0.1', 0), _Ds1214Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # 1. Genuine ds1214 via rolling official alias `deepseek-flash`
        r_ok = ident.run_identification(
            {
                'mode': 'http',
                'engine': 'dubias',
                'protocol': 'openai',
                'endpoint': f'http://127.0.0.1:{port}/v1/chat/completions',
                'apiKey': 'sk-ds-test-secret-001',
                'model': 'deepseek-flash',
                'includeTokenizer': True,
            },
            allow_network=False,
        )
        assert r_ok['engine'] == 'dubias'
        assert r_ok['metricMode'] == 'prob'
        assert r_ok['verdict'] == 'MATCHED_CLAIMED'
        assert r_ok['topMatches'][0]['model'] == 'deepseek-v4.1-flash-1214'
        assert r_ok['tokenizer']['supported'] is True
        assert r_ok['tokenizer']['verdict']['top']['id'] == 'deepseek-v3'
        assert 'sk-ds-test-secret-001' not in json.dumps(r_ok)

        # 2. Relay claims ds1214 but still serves stale 1017 batch -> SUSPECTED_SWAP!
        state_box['true_model'] = 'deepseek-v4.1-flash-1017'
        state_box['idx'] = 0
        r_stale = ident.run_identification(
            {
                'mode': 'http',
                'engine': 'dubias',
                'protocol': 'openai',
                'endpoint': f'http://127.0.0.1:{port}/v1/chat/completions',
                'apiKey': 'sk-ds-test-secret-001',
                'model': 'ds1214',
                'includeTokenizer': True,
            },
            allow_network=False,
        )
        assert r_stale['verdict'] == 'SUSPECTED_SWAP'
        assert r_stale['topMatches'][0]['model'] == 'deepseek-v4.1-flash-1017'
        assert r_stale['claimedRef'] == 'deepseek-v4.1-flash-1214'
    finally:
        server.shutdown()
        server.server_close()



def test_desktop_harvest_dsh_cli_and_mcp_dubias_ds1214(tmp_path):
    """Verify dsh CLI registration, Desktop Harvest paste of real ds1214 outputs, and MCP Dubias tools."""
    import bench_fingerprint_mcp as MCP
    import desktop_probe as DP
    import model_identifier as MI
    import probe_runner as PB

    assert 'dsh' in PB.ALLOWED_CLI_AGENTS
    assert any(c['key'] == 'dsh' for c in DP.DESKTOP_CLIENTS)

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom.json',
        runs_store_path=tmp_path / 'runs.json',
    )
    demo = json.loads((DEMO / 'app' / 'data' / 'dubias_demo_samples.json').read_text(encoding='utf-8'))
    ds1214_outs = demo['deepseek-v4.1-flash-1214']['outputs']

    # Desktop paste auto-detects Dubias integer sequence and identifies ds1214
    mgr = DP.DesktopHarvestManager(ident)
    mgr.reset(client='dsh', profile='quick', claimed_model='ds1214')
    last = None
    for item in ds1214_outs:
        last = mgr.ingest_paste(text=item['text'], client='dsh', claimed_model='ds1214')
    assert last is not None
    assert last['engine'] == 'dubias'
    assert last['run']['verdict'] == 'MATCHED_CLAIMED'
    assert last['run']['topMatches'][0]['model'] == 'deepseek-v4.1-flash-1214'

    # MCP exposes Dubias v2 tools and identifies ds1214
    tools = MCP.handle_rpc_request({'jsonrpc': '2.0', 'id': 10, 'method': 'tools/list'}, identifier=ident)
    names = {t['name'] for t in tools['result']['tools']}
    assert {'get_dubias_challenges', 'identify_from_dubias_outputs'} <= names

    ch_resp = MCP.handle_rpc_request(
        {'jsonrpc': '2.0', 'id': 11, 'method': 'tools/call', 'params': {'name': 'get_dubias_challenges', 'arguments': {'count': 3}}},
        identifier=ident,
    )
    ch_data = json.loads(ch_resp['result']['content'][0]['text'])
    assert len(ch_data['challenges']) == 3

    id_resp = MCP.handle_rpc_request(
        {
            'jsonrpc': '2.0',
            'id': 12,
            'method': 'tools/call',
            'params': {
                'name': 'identify_from_dubias_outputs',
                'arguments': {'outputs': [o['text'] for o in ds1214_outs], 'claimed_model': 'deepseek-flash'},
            },
        },
        identifier=ident,
    )
    id_data = json.loads(id_resp['result']['content'][0]['text'])
    assert id_data['verdict'] == 'MATCHED_CLAIMED'
    assert id_data['topMatches'][0]['model'] == 'deepseek-v4.1-flash-1214'


def test_http_base_url_auto_completion():
    """Verify Base URLs like https://d1api.xin/v1 automatically resolve to /v1/chat/completions or /v1/messages."""
    import probe_runner as PB

    assert PB._validate_http_url('https://d1api.xin/v1', protocol='openai') == 'https://d1api.xin/v1/chat/completions'
    assert PB._validate_http_url('https://d1api.xin/v1/', protocol='openai') == 'https://d1api.xin/v1/chat/completions'
    assert PB._validate_http_url('https://api.deepseek.com', protocol='openai') == 'https://api.deepseek.com/v1/chat/completions'
    assert PB._validate_http_url('https://openrouter.ai/api/v1', protocol='openai') == 'https://openrouter.ai/api/v1/chat/completions'
    assert PB._validate_http_url('https://api.deepseek.com/v1/chat/completions', protocol='openai') == 'https://api.deepseek.com/v1/chat/completions'
    assert PB._validate_http_url('https://api.anthropic.com/v1', protocol='anthropic') == 'https://api.anthropic.com/v1/messages'
    assert PB._validate_http_url('https://api.anthropic.com', protocol='anthropic') == 'https://api.anthropic.com/v1/messages'


def test_http_call_retries_transient_remote_disconnect():
    """Verify _http_call automatically retries when a relay drops a socket once mid-burst."""
    import probe_runner as PB

    attempts = {'n': 0}

    class _FlakyHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            if length:
                self.rfile.read(length)
            attempts['n'] += 1
            if attempts['n'] == 1:
                self.connection.close()
                return
            raw = json.dumps({
                'model': 'deepseek-v4.1-flash-1017',
                'choices': [{'message': {'role': 'assistant', 'content': 'tiger'}}],
                'usage': {'prompt_tokens': 22, 'completion_tokens': 2},
            }).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), _FlakyHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        res = PB._http_call(
            protocol='openai',
            endpoint=f'http://127.0.0.1:{port}/v1',
            model='deepseek-v4.1-flash-1017',
            api_key='',
            prompt='animal?',
            max_tokens=512,
        )
        assert attempts['n'] == 2
        assert res['text'] == 'tiger'
    finally:
        server.shutdown()
        server.server_close()


def test_fetch_endpoint_models_url_derivation_loopback_and_guard():
    """Verify /v1/models URL derivation, loopback GET with Auth header, API key redaction, and CSRF guard."""
    import probe_runner as PB

    assert PB._resolve_models_url('https://d1api.xin/v1') == 'https://d1api.xin/v1/models'
    assert PB._resolve_models_url('https://d1api.xin/v1/chat/completions') == 'https://d1api.xin/v1/models'
    assert PB._resolve_models_url('https://api.deepseek.com') == 'https://api.deepseek.com/v1/models'
    assert PB._resolve_models_url('https://api.anthropic.com/v1/messages', protocol='anthropic') == 'https://api.anthropic.com/v1/models'

    seen_auth: list[str] = []

    class _ModelsHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            seen_auth.append(self.headers.get('Authorization', ''))
            if self.path != '/v1/models':
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps({
                'object': 'list',
                'data': [
                    {'id': 'deepseek-v4.1-flash-1214'},
                    {'id': 'deepseek-v4.1-flash-1017'},
                    {'id': 'gpt-6.3-astra'},
                ],
            }).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), _ModelsHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    secret = 'sk-models-secret-never-leak-42'
    try:
        res = PB.fetch_endpoint_models(
            protocol='openai',
            endpoint=f'http://127.0.0.1:{port}/v1/chat/completions',
            api_key=secret,
            allow_network=False,  # loopback allowed in unit test
        )
        assert res['simulated'] is False
        assert res['count'] == 3
        assert 'deepseek-v4.1-flash-1214' in res['models']
        assert any(secret in a for a in seen_auth)
        assert secret not in json.dumps(res)
    finally:
        server.shutdown()
        server.server_close()

    # FastAPI route guard + offline demo list
    state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False, is_capture=True)
    api = create_app(state)
    try:
        with TestClient(api) as client:
            assert client.post('/api/fingerprint/models', json={'endpoint': 'https://d1api.xin/v1'}).status_code == 403
            r_ok = client.post(
                '/api/fingerprint/models',
                headers={'X-Bench-Fingerprint': '1'},
                json={'protocol': 'openai', 'endpoint': 'https://d1api.xin/v1'},
            )
            assert r_ok.status_code == 200
            data = r_ok.json()
            assert data['simulated'] is True
            assert 'deepseek-v4.1-flash-1214' in data['models']
    finally:
        state.stop()


def test_dubias_bank_update_sha_verification_and_rollback(tmp_path):
    """Test Git SHA verification (tamper rejected), atomic official bank update, and 1-click rollback."""
    import hashlib
    import dubias_detector as DD
    import model_identifier as MI

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom.json',
        runs_store_path=tmp_path / 'runs.json',
    )
    orig_bin = DD.SHARED_DETECTOR_PATH.read_bytes()
    updated_bin = orig_bin.replace(b'2026-12-22T07:32:45.044Z', b'2026-12-23T09:00:00.000Z', 1)
    assert updated_bin != orig_bin and len(updated_bin) == len(orig_bin)
    updated_blob = hashlib.sha1(f'blob {len(updated_bin)}\0'.encode('ascii') + updated_bin).hexdigest()
    tok_bytes = MI.TOKENIZER_BANK_PATH.read_bytes()
    tok_blob = hashlib.sha1(f'blob {len(tok_bytes)}\0'.encode('ascii') + tok_bytes).hexdigest()

    srv_mode = {'tamper': True, 'commit': 'abcdef1234567890abcdef1234567890abcdef12'}

    class _GitHubMockHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.path.endswith('/commits/main'):
                body = json.dumps({'sha': srv_mode['commit']}).encode('utf-8')
            elif '/git/trees/' in self.path:
                body = json.dumps({
                    'tree': [
                        {'path': 'data/shared_detector.bin', 'sha': updated_blob, 'size': len(updated_bin)},
                        {'path': 'data/tokenizer_bank.json', 'sha': tok_blob, 'size': len(tok_bytes)},
                    ],
                }).encode('utf-8')
            elif self.path.endswith('/data/shared_detector.bin'):
                body = (updated_bin[:-4] + b'XXXX') if srv_mode['tamper'] else updated_bin
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), _GitHubMockHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{port}'
    try:
        # 1. Tampered binary fails SHA-1 verification and leaves bundled bank intact
        try:
            ident.update_dubias_bank(allow_network=False, api_base=base, raw_base=base)
            assert False, 'Expected RuntimeError on tampered binary'
        except RuntimeError as exc:
            assert '完整性校验失败' in str(exc)
        assert ident.dubias_bank_status()['source'] == 'bundled'

        # 2. Valid SHA-1 update succeeds, hot-reloads new builtAt, enables rollback
        srv_mode['tamper'] = False
        res = ident.update_dubias_bank(allow_network=False, api_base=base, raw_base=base)
        assert res['updated'] is True
        assert res['bankStatus']['source'] == 'updated'
        assert res['bankStatus']['builtAt'] == '2026-12-23'
        assert res['bankStatus']['canRollback'] is True
        assert res['bankStatus']['modelsCount'] == 89

        # 3. Repeated check reports already up-to-date
        res2 = ident.update_dubias_bank(allow_network=False, api_base=base, raw_base=base)
        assert res2['updated'] is False
        assert res2['upToDate'] is True

        # 4. Rollback restores bundled bank cleanly
        rb = ident.rollback_dubias_bank()
        assert rb['rolledBack'] is True
        assert rb['bankStatus']['source'] == 'bundled'
        assert rb['bankStatus']['builtAt'] == '2026-12-22'
        assert rb['bankStatus']['canRollback'] is False
    finally:
        server.shutdown()
        server.server_close()


def test_cross_time_channel_drift_snapshot_detection(tmp_path):
    """Verify pinning a Day-1 relay snapshot flags Day-2 silent 1214->1017 batch swap without touching official bank."""
    import model_identifier as MI

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom.json',
        runs_store_path=tmp_path / 'runs.json',
    )
    r1 = ident.run_identification(
        {
            'mode': 'http',
            'engine': 'dubias',
            'endpoint': 'https://d1api.xin/v1/chat/completions',
            'model': 'deepseek-v4.1-flash-1214',
            'simScenario': 'ds1214_match',
            'includeTokenizer': True,
        },
        allow_network=False,
    )
    snap = ident.save_ident_snapshot(r1['id'])
    assert snap['top1Model'] == 'deepseek-v4.1-flash-1214'
    assert snap['channelKey'] == 'd1api.xin::deepseek-v4.1-flash-1214'
    assert len(ident.custom_models) == 0  # Snapshot never pollutes official custom bank!

    # Day 2: same host (even with shorter /v1 Base URL) silently serves stale 1017 batch
    r2 = ident.run_identification(
        {
            'mode': 'http',
            'engine': 'dubias',
            'endpoint': 'https://d1api.xin/v1',
            'model': 'deepseek-v4.1-flash-1214',
            'simScenario': 'ds1214_stale_1017',
            'includeTokenizer': True,
        },
        allow_network=False,
    )
    dc = r2.get('driftCompare')
    assert dc is not None
    assert dc['basis'] == 'snapshot'
    assert dc['status'] == 'alert'
    assert dc['top1Changed'] is True
    assert dc['refTop1'] == 'deepseek-v4.1-flash-1214'
    assert dc['curTop1'] == 'deepseek-v4.1-flash-1017'
    assert '核对参考版本' in dc['summary']

    # Verify FastAPI guards for bank/update, bank/rollback, ident-snapshot
    state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False, is_capture=True)
    api = create_app(state)
    try:
        with TestClient(api) as client:
            assert client.post('/api/fingerprint/bank/update', json={}).status_code == 403
            assert client.post('/api/fingerprint/ident-snapshot', json={'runId': 'x'}).status_code == 403
            r_upd = client.post('/api/fingerprint/bank/update', headers={'X-Bench-Fingerprint': '1'}, json={})
            assert r_upd.status_code == 200
            assert r_upd.json()['simulated'] is True
            first_run_id = r_upd.json()['overview']['identification']['runs'][0]['id']
            r_sn = client.post(
                '/api/fingerprint/ident-snapshot',
                headers={'X-Bench-Fingerprint': '1'},
                json={'runId': first_run_id},
            )
            assert r_sn.status_code == 200
            assert r_sn.json()['snapshot']['runId'] == first_run_id
    finally:
        state.stop()


def test_bugfix_desktop_harvest_uses_live_agents_path_field(tmp_path):
    """Regression: live_agents.py puts path in `path` and bool `True` in `journal`; harvest must find the file."""
    import desktop_probe as DP
    import model_identifier as MI

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom.json',
        runs_store_path=tmp_path / 'runs.json',
    )
    mgr = DP.DesktopHarvestManager(ident)
    snap = mgr.reset(client='antigravity', profile='quick', claimed_model='anthropic/claude-opus-4.6')
    code = snap['sessionCode']

    ref = ident.pamela['models']['anthropic/claude-opus-4.6']
    answers_json = {
        cid: [sorted(ref[cid]['counts'].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]] * 5
        for cid in snap['promptPack']['cellIds']
    }
    journal = tmp_path / 'live-transcript.jsonl'
    journal.write_text(
        '\n'.join([
            json.dumps({'role': 'user', 'content': f'[BENCH-FP:{code}] please answer'}),
            json.dumps({'role': 'assistant', 'content': json.dumps(answers_json, ensure_ascii=False)}),
        ]) + '\n',
        encoding='utf-8',
    )

    live_snap = {
        'agents': [
            {'agent': 'antigravity', 'path': '', 'journal': False},
            {'agent': 'antigravity', 'path': str(journal), 'journal': True},
        ],
    }
    res = mgr.harvest_logs(live_snapshot=live_snap, client='antigravity', allow_live_host=True)
    assert res['journalsChecked'] == 1
    assert res['newTurns'] == 1
    assert res['added'] == 20
    assert res['run'] is not None
    assert res['run']['verdict'] == 'MATCHED_CLAIMED'


def test_bugfix_l0_baseline_persists_dedups_and_avoids_self_poisoning(tmp_path):
    """Regression: L0 passive baselines persist to disk, deduplicate repeated polls, and evaluate before update."""
    import model_fingerprint as MF

    store_file = tmp_path / 'passive-fp.json'
    eng = MF.PassiveFingerprintEngine(store_path=store_file, is_demo=False)
    models_payload = {
        'cards': [{'agent': 'codex', 'name': 'Codex', 'kind': 'CLI', 'installed': True, 'runtimeActive': True,
                   'defaultModel': 'gpt-6-luna', 'activeModel': 'gpt-6-luna', 'provider': 'openai'}],
    }
    healthy_session = {
        'agent': 'codex',
        'session_id': 'sess-healthy-1',
        'model': 'gpt-6-luna',
        'request_model': 'gpt-6-luna',
        'running': True,
        'last_event_at': 1006.0,
        'turns': 5,
        'tool_calls': 6,
        'tool_successes': 6,
        'tool_failures': 0,
        'repeat_calls': 0,
        'input_tokens': 50000,
        'output_tokens': 2000,
        'cached_tokens': 35000,
        'model_last_tps': 90.0,
        'speed_series': [[1001.0 + i, v] for i, v in enumerate([92.0, 91.0, 93.0, 89.0, 90.0, 92.0])],
        'events': [],
    }
    live_healthy = {'agents': [healthy_session]}

    # Repeated polls of the exact same session must NOT duplicate samples
    for _ in range(8):
        eng.build_overview(live_healthy, models_payload)

    assert store_file.is_file(), 'Passive baseline must persist to disk'
    bkey = 'codex:openai:gpt-6-luna'
    assert len(eng._history[bkey]['tpsSamples']) == 6
    assert len(eng._history[bkey]['cacheSamples']) == 1
    assert len(eng._history[bkey]['outSamples']) == 1

    # Reload from disk into a fresh engine instance
    eng2 = MF.PassiveFingerprintEngine(store_path=store_file, is_demo=False)
    assert eng2._history[bkey]['tpsMedian'] == 91.5
    assert eng2._history[bkey]['cacheHitRate'] == 0.7
    assert eng2._history[bkey]['outputPerTurn'] == 400.0

    # Degraded session (starts already slow at ~42 tok/s + cache collapse + loop) must stay degraded across polls
    bad_session = {
        'agent': 'codex',
        'session_id': 'sess-bad-2',
        'model': 'gpt-6-luna',
        'request_model': 'gpt-6-luna',
        'effort': 'high',
        'running': True,
        'last_event_at': 2010.0,
        'turns': 6,
        'tool_calls': 18,
        'tool_successes': 12,
        'tool_failures': 6,
        'repeat_calls': 6,
        'input_tokens': 100000,
        'output_tokens': 300,
        'cached_tokens': 2000,
        'model_last_tps': 42.0,
        'speed_series': [[2001.0 + i, v] for i, v in enumerate([44.0, 42.0, 43.0, 41.0, 42.0, 40.0])],
        'events': [{'kind': 'tool_end', 'tool': 'Edit', 'status': 'error', 'text': 'invalid JSON argument'}],
    }
    for _ in range(5):
        ov = eng2.build_overview({'agents': [bad_session]}, models_payload)
        row = ov['rows'][0]
        assert row['riskLevel'] == 'degraded'
    # Quality baselines (cache/output) must NOT have been poisoned by the degraded session
    assert eng2._history[bkey]['cacheHitRate'] == 0.7
    assert eng2._history[bkey]['outputPerTurn'] == 400.0


def test_bugfix_page_hinkley_reference_mean_and_recent_tools_order():
    """Regression: Page-Hinkley catches sustained drop vs reference_mean, and recent_tools preserves chronological order."""
    from degradation_detector import _tool_correction_stats

    ph = PageHinkleyDetector(delta=0.10, threshold=0.45, min_samples=6, direction='down')
    assert ph.evaluate([45.0, 44.0, 46.0, 45.0, 44.0, 45.0], reference_mean=90.0)['drifted'] is True
    assert ph.evaluate([88.0, 91.0, 89.0, 90.0, 88.0, 92.0, 89.0, 90.0], reference_mean=90.0)['drifted'] is False

    # Chronological oldest-first recent_tools (as emitted by live_agents.py)
    corr = _tool_correction_stats({
        'events': [],
        'recent_tools': [
            {'name': 'Edit', 'status': 'error', 'start': 10.0, 'error': 'invalid JSON argument'},
            {'name': 'Edit', 'status': 'error', 'start': 20.0, 'error': 'patch failed'},
            {'name': 'Edit', 'status': 'success', 'start': 30.0},
        ],
    })
    assert corr['errorEpisodes'] == 1
    assert corr['recoveredEpisodes'] == 1
    assert corr['recoveryRate'] == 1.0
    assert corr['schemaErrors'] == 2


def test_bugfix_live_agents_request_model_and_tool_error_text(tmp_path):
    """Regression: live_agents.py populates request_model and tool_end error text for L0 detection."""
    import live_agents as LA

    journal = tmp_path / 'claude-session.jsonl'
    rows = [
        {'type': 'api-request', 'timestamp': '2026-12-15T10:00:00Z', 'id': 'r1',
         'params': {'model': 'claude-opus-4-6', 'output_config': {'effort': 'high'}}},
        {'type': 'user', 'timestamp': '2026-12-15T10:00:01Z',
         'message': {'content': [{'type': 'text', 'text': 'fix parser'}]}},
        {'type': 'assistant', 'timestamp': '2026-12-15T10:00:03Z', 'requestedModel': 'claude-opus-4-6',
         'message': {'id': 'm1', 'model': 'claude-haiku-4-5',
                     'usage': {'input_tokens': 5000, 'output_tokens': 120},
                     'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Edit', 'input': {'file': 'a.py'}}]}},
        {'type': 'user', 'timestamp': '2026-12-15T10:00:04Z',
         'message': {'content': [{'type': 'tool_result', 'tool_use_id': 't1', 'is_error': True,
                                  'content': 'Error: invalid JSON argument (schema mismatch)'}]}},
    ]
    journal.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
    adapter = next(a for a in LA.ADAPTERS if a.key == 'claude')
    st = LA.SessionState(adapter, journal, project='demo', session_id='s1')
    st.read_new()
    snap = st.snapshot(now=1797329000.0, running=True)
    assert snap['request_model'] == 'claude-opus-4-6'
    assert snap['model'] == 'claude-haiku-4-5'
    tool_ends = [ev for ev in snap['events'] if ev.get('kind') == 'tool_end']
    assert len(tool_ends) == 1
    assert 'invalid JSON argument' in str(tool_ends[0].get('text') or '')

    deg = evaluate_session_degradation(snap)
    assert any(sig['key'] == 'identity' and sig['status'] == 'alert' for sig in deg['signals'])
    assert deg['metrics']['schemaErrors'] >= 1


def test_bugfix_pamela_catches_same_vendor_downgrade_and_snapshot_prob_pct(tmp_path):
    """Regression: Pamela must NOT pardon same-vendor downgrade as MATCHED_CLAIMED, and snapshot reads probabilityPct."""
    import model_identifier as MI

    ident = MI.ModelIdentifier(
        custom_bank_path=tmp_path / 'custom.json',
        runs_store_path=tmp_path / 'runs.json',
    )
    # Same-vendor swap: claimed Opus has JSD=0.56 (below 0.629 threshold) while Haiku is Top-1 at JSD=0.18 (gap=0.38)
    fake_comp = {
        'matches': [
            {'model': 'anthropic/claude-haiku-4.5', 'vendor': 'anthropic', 'vendorName': 'Anthropic',
             'source': 'pamela-161', 'meanJsd': 0.18, 'similarityPct': 82.0, 'rank': 1},
            {'model': 'anthropic/claude-opus-4.6', 'vendor': 'anthropic', 'vendorName': 'Anthropic',
             'source': 'pamela-161', 'meanJsd': 0.56, 'similarityPct': 44.0, 'rank': 4},
        ],
        'claimedRef': 'anthropic/claude-opus-4.6',
        'claimedMatch': {'model': 'anthropic/claude-opus-4.6', 'vendor': 'anthropic', 'vendorName': 'Anthropic',
                         'source': 'pamela-161', 'meanJsd': 0.56, 'similarityPct': 44.0, 'rank': 4},
        'activeCells': 8,
    }
    verdict = ident._evaluate_verdict(
        comparison=fake_comp,
        tokenizer_report={'supported': False},
        claimed_model='anthropic/claude-opus-4.6',
        profile_key='standard',
        cells_count=8,
        samples_per_cell=5,
        valid_samples=40,
        requested_samples=40,
    )
    assert verdict['verdict'] == 'SUSPECTED_SWAP'
    assert '同厂' in verdict['summary']

    # Snapshot summary must read `probabilityPct` emitted by dubias_detector.py
    summary = ident._extract_snapshot_summary({
        'id': 'ident-test', 'mode': 'http', 'target': 'https://api.deepseek.com/v1',
        'claimedModel': 'deepseek-v4.1-flash-1214', 'engine': 'dubias',
        'topMatches': [{'model': 'deepseek-v4.1-flash-1214', 'probabilityPct': 91.54, 'similarityPct': 91.5, 'score': 3.2}],
    })
    assert summary['top1Pct'] == 91.54


def test_bugfix_probe_runner_reasoning_compat_and_cli_estimated_tokens(monkeypatch):
    """Regression: OpenAI 400 max_completion_tokens/temperature adaptation, larger reasoning budgets, and CLI estimated usage."""
    import probe_runner as PB

    seen_bodies: list[dict] = []
    cache_calls = {'n': 0}

    answers = {v['prompt']: (v['expected'] if k == 'needle' else json.dumps(v['expected'])) for k,v in _generate_dynamic_tasks(202699).items()}
    class StrictReasoningHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            seen_bodies.append(body)
            # Simulate strict OpenAI reasoning endpoint rejecting `max_tokens` and `temperature`
            if 'max_tokens' in body:
                err = json.dumps({'error': {'message': "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."}}).encode()
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(err)))
                self.end_headers()
                self.wfile.write(err)
                return
            if body.get('reasoning_effort') and 'temperature' in body:
                err = json.dumps({'error': {'message': "Unsupported parameter: 'temperature' is not supported with reasoning_effort"}}).encode()
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(err)))
                self.end_headers()
                self.wfile.write(err)
                return

            msgs = body.get('messages') or []
            user_prompt = msgs[-1].get('content', '') if msgs else ''
            sys_prompt = next((m.get('content', '') for m in msgs if m.get('role') == 'system'), '')
            text = 'OK'
            cache_read = 0
            if sys_prompt:
                assert len(sys_prompt.split()) == 1380 and len(set(sys_prompt.split())) > 1300
                cache_calls['n'] += 1
                if cache_calls['n'] in (2,4):
                    cache_read = 4500
            elif '1 and 20' in user_prompt or '1 到 20' in user_prompt:
                text = '7'
            elif 'common English noun' in user_prompt:
                text = 'river'
            elif user_prompt in answers:
                text = answers[user_prompt]

            reasoning_toks = 400 if body.get('reasoning_effort') == 'high' else 20
            resp = {
                'model': body.get('model'),
                'system_fingerprint': 'fp_strict_reason_01',
                'choices': [{'message': {'content': text}}],
                'usage': {
                    'prompt_tokens': 5000 if sys_prompt else 30,
                    'completion_tokens': 10 + reasoning_toks,
                    'prompt_tokens_details': {'cached_tokens': cache_read},
                    'completion_tokens_details': {'reasoning_tokens': reasoning_toks},
                },
            }
            raw = json.dumps(resp).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), StrictReasoningHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        res = PB.run_probe_suite(
            mode='http',
            suite='full',
            protocol='openai',
            endpoint=f'http://127.0.0.1:{port}/v1/chat/completions',
            model='gpt-6.3-astra',
            runs=1,
            seed=202699,
            allow_network=False,
        )
        assert res['authenticity'] == 'unassessed'
        high_calls = [b for b in seen_bodies if b.get('reasoning_effort') == 'high' and 'max_completion_tokens' in b]
        assert high_calls and high_calls[0]['max_completion_tokens'] >= 2048
        assert 'temperature' not in high_calls[0]
    finally:
        server.shutdown()
        server.server_close()

    # CLI returning no real usage (promptTokensEstimated=True) must NOT claim 100-score tokenizer consistency
    monkeypatch.setattr(PB, '_cli_call', lambda **kw: {
        'text': 'OK',
        'reasoningText': '',
        'responseModel': kw.get('model') or 'codex-model',
        'systemFingerprint': 'cli:codex',
        'promptTokens': max(1, len(kw.get('prompt', '')) // 3),
        'promptTokensEstimated': True,
        'completionTokens': 2,
        'cacheReadTokens': 0,
        'reasoningTokens': 0,
        'elapsedMs': 50.0,
        'codexTurnState': '',
        'safetyBuffering': '',
    })
    res_cli = PB.run_probe_suite(
        mode='cli',
        suite='quick',
        cli_agent='codex',
        model='gpt-6-luna',
        runs=2,
        seed=202699,
        allow_network=True,
    )
    tok_probe = next(p for p in res_cli['probes'] if p['key'] == 'tokenizer_protocol')
    assert tok_probe['score'] is None and tok_probe['status'] == 'info'
    assert res_cli['tokenizerVector'] == []


def test_fetch_endpoint_models_incomplete_read_curl_fallback(monkeypatch):
    """When stdlib urllib raises IncompleteRead on GET /models, fall back cleanly to curl via stdin config."""
    import http.client
    import subprocess
    import probe_runner as PB

    secret = 'sk-curl-fallback-secret-99'
    seen_inputs: list[bytes] = []
    seen_cmds: list[list[str]] = []

    def fail_incomplete(req, timeout=15):
        raise http.client.IncompleteRead(b'{"data": [', 100)

    def fake_run(cmd, input=None, capture_output=False, timeout=None, creationflags=0):
        seen_cmds.append(list(cmd))
        seen_inputs.append(input or b'')
        payload = json.dumps({
            'data': [
                {'id': 'kimi-k3.1-pro'},
                {'id': 'glm-5.4'},
            ]
        }) + '\n__AGENTBENCH_HTTP_CODE__:200\n'
        return subprocess.CompletedProcess(cmd, 0, stdout=payload.encode('utf-8'), stderr=b'')

    monkeypatch.setattr(PB.urllib.request, 'urlopen', fail_incomplete)
    monkeypatch.setattr(PB.shutil, 'which', lambda name: 'C:\\Windows\\system32\\curl.EXE' if name == 'curl' else None)
    monkeypatch.setattr(PB.subprocess, 'run', fake_run)

    res = PB.fetch_endpoint_models(
        protocol='openai',
        endpoint='https://opencode.ai/inference/go/openai/v1',
        api_key=secret,
        allow_network=True,
    )
    assert res['count'] == 2
    assert res['models'] == ['glm-5.4', 'kimi-k3.1-pro']
    assert seen_cmds and '-K' in seen_cmds[0] and '-' in seen_cmds[0]
    assert secret not in ' '.join(seen_cmds[0])  # secret must pass over stdin, not argv
    assert secret.encode('utf-8') in seen_inputs[0]

    def fake_run_401(cmd, input=None, capture_output=False, timeout=None, creationflags=0):
        body = f'{{"error":"invalid {secret}"}}\n__AGENTBENCH_HTTP_CODE__:401\n'
        return subprocess.CompletedProcess(cmd, 0, stdout=body.encode('utf-8'), stderr=b'')

    monkeypatch.setattr(PB.subprocess, 'run', fake_run_401)
    try:
        PB.fetch_endpoint_models(
            protocol='openai',
            endpoint='https://opencode.ai/inference/go/openai/v1',
            api_key=secret,
            allow_network=True,
        )
        assert False, 'Expected RuntimeError for HTTP 401'
    except RuntimeError as exc:
        msg = str(exc)
        assert 'HTTP 401' in msg
        assert secret not in msg


def test_opencode_session_header_injection(monkeypatch):
    """OpenCode endpoints must receive stable x-opencode-session headers; other hosts stay untouched."""
    import io
    import probe_runner as PB

    seen_headers: list[dict[str, str]] = []

    class _FakeResp:
        def __init__(self):
            self.headers = {}
            self._buf = io.BytesIO(json.dumps({
                'model': 'deepseek-v4.1-flash',
                'choices': [{'message': {'content': 'ok'}}],
                'usage': {'prompt_tokens': 5, 'completion_tokens': 1},
            }).encode('utf-8'))

        def read1(self, n=-1):
            return self._buf.read(n)

        def read(self):
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=25):
        seen_headers.append({k.lower(): v for k, v in req.header_items()})
        return _FakeResp()

    monkeypatch.setattr(PB.urllib.request, 'urlopen', fake_urlopen)

    PB._http_call(
        protocol='openai',
        endpoint='https://opencode.ai/inference/go/openai/v1',
        model='deepseek-v4.1-flash',
        api_key='oc_test',
        prompt='hi',
        session_id='ses_fixed_123',
    )
    PB._http_call(
        protocol='openai',
        endpoint='https://opencode.ai/inference/go/openai/v1',
        model='deepseek-v4.1-flash',
        api_key='oc_test',
        prompt='hi',
    )
    PB._http_call(
        protocol='openai',
        endpoint='https://api.openai.com/v1',
        model='gpt-6.3-astra',
        api_key='sk_test',
        prompt='hi',
    )

    assert seen_headers[0].get('x-opencode-session') == 'ses_fixed_123'
    assert str(seen_headers[1].get('x-opencode-session') or '').startswith('ses_ab_')
    assert 'x-opencode-session' not in seen_headers[2]


def test_http_call_incomplete_read_uses_transport_error_and_single_batch_ident(monkeypatch, tmp_path):
    """Ensure _http_call handles IncompleteRead cleanly and identification runs once without effort sweeping."""
    import http.client
    import pytest
    import probe_runner as PB
    import model_identifier as MI

    attempts = {'n': 0}

    def fail_incomplete(req, timeout=25):
        attempts['n'] += 1
        raise http.client.IncompleteRead(b'{"choices":', 10)

    monkeypatch.setattr(PB.urllib.request, 'urlopen', fail_incomplete)
    monkeypatch.setattr(PB.time, 'sleep', lambda _s: None)
    with pytest.raises(PB.ProbeTransportError, match='网络连接中断'):
        PB._http_call(
            protocol='openai',
            endpoint='http://127.0.0.1:1/v1',
            model='gpt-6.3-astra',
            api_key='',
            prompt='hi',
            replay_transient=False,
        )
    assert attempts['n'] == 1

    ident = MI.ModelIdentifier(custom_bank_path=tmp_path / 'bank.json', runs_store_path=tmp_path / 'runs.json')
    monkeypatch.setattr(ident.tok_bank, 'next_probes', lambda post, asked, size: [])
    calls = {'n': 0}

    def fake_http(**kwargs):
        calls['n'] += 1
        assert 'strict_effort' not in kwargs
        if '<<<' in kwargs.get('prompt', ''):
            return {'text': 'OK', 'promptTokens': 15, 'responseModel': 'gpt-6.3-astra'}
        return {'text': ' '.join(str((i * 17) % 300 + 1) for i in range(310)), 'promptTokens': 100, 'responseModel': 'gpt-6.3-astra'}

    monkeypatch.setattr(PB, '_http_call', fake_http)
    res = ident.run_identification(
        {'engine': 'dubias', 'mode': 'http', 'endpoint': 'http://127.0.0.1:1/v1', 'model': 'gpt-6.3-astra', 'includeTokenizer': False},
        allow_network=True,
    )
    assert calls['n'] == 3
    assert 'effortAudit' not in res
    assert res['samplesValid'] == 3


def test_last_call_cache_and_average_cache_propagation(tmp_path):
    """Per-call last cache rate and session average cache rate propagate from live_agents to Monitor and L0."""
    import json
    import live_agents as LA
    import live_monitor as LM
    import model_fingerprint as MF
    from degradation_detector import evaluate_session_degradation

    codex_path = tmp_path / 'rollout-codex.jsonl'
    events = [
        {'timestamp': '2026-12-15T10:00:00Z', 'type': 'session_meta',
         'payload': {'id': 's1', 'cwd': 'D:/demo', 'model_provider': 'd1api'}},
        {'timestamp': '2026-12-15T10:00:01Z', 'type': 'turn_context',
         'payload': {'model': 'gpt-6.3-astra', 'effort': 'high'}},
        # Call 1: 10000 input, 9000 cached (90%)
        {'timestamp': '2026-12-15T10:00:10Z', 'type': 'event_msg',
         'payload': {'type': 'token_count', 'info': {
             'total_token_usage': {'input_tokens': 10000, 'cached_input_tokens': 9000, 'output_tokens': 200},
             'last_token_usage': {'input_tokens': 10000, 'cached_input_tokens': 9000, 'output_tokens': 200},
         }}},
        {'timestamp': '2026-12-15T10:00:12Z', 'type': 'response_item',
         'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'step 1 done'}]}},
        # Call 2 (e.g. after routing/cache miss): 20000 input, 2000 cached (10%)
        {'timestamp': '2026-12-15T10:00:20Z', 'type': 'event_msg',
         'payload': {'type': 'token_count', 'info': {
             'total_token_usage': {'input_tokens': 30000, 'cached_input_tokens': 11000, 'output_tokens': 400},
             'last_token_usage': {'input_tokens': 20000, 'cached_input_tokens': 2000, 'output_tokens': 200},
         }}},
    ]
    codex_path.write_text('\n'.join(json.dumps(e) for e in events) + '\n', encoding='utf-8')
    adapter = LA.Adapter('codex', 'Codex', ('codex.exe',), '.codex', root=tmp_path)
    sess = LA.SessionState(adapter, codex_path, 'demo', 's1')
    sess.read_new()
    snap = sess.snapshot(now=1797300030.0, running=True)

    # Last call is 2000/20000 = 10%, session avg is 11000/30000 = 36.67%
    assert snap['last_cached_tokens'] == 2000
    assert snap['last_cache_input_tokens'] == 20000
    assert abs(snap['last_cache_rate'] - 0.1) < 1e-4
    assert abs(snap['avg_cache_rate'] - (11000 / 30000)) < 1e-4

    view = LM.build_view(snap, now=1797300030.0)
    assert view['tokens']['last_cached'] == 2000
    assert view['tokens']['last_cache_input'] == 20000
    assert abs(view['tokens']['last_cache_rate'] - 0.1) < 1e-4
    assert abs(view['tokens']['avg_cache_rate'] - (11000 / 30000)) < 1e-4

    deg = evaluate_session_degradation(snap, declared_model='gpt-6.3-astra')
    assert abs(deg['metrics']['lastCacheHitRate'] - 0.1) < 1e-4
    assert abs(deg['metrics']['avgCacheHitRate'] - (11000 / 30000)) < 1e-4
    assert abs(deg['metrics']['cacheHitRate'] - 0.1) < 1e-4

    eng = MF.PassiveFingerprintEngine(store_path=tmp_path / 'fp.json', is_demo=True)
    ov = eng.build_overview({'agents': [snap]}, {'cards': [{'agent': 'codex', 'name': 'Codex', 'defaultModel': 'gpt-6.3-astra'}]})
    row = ov['rows'][0]
    assert abs(row['cacheHitRate'] - 0.1) < 1e-4
    assert abs(row['lastCacheHitRate'] - 0.1) < 1e-4
    assert abs(row['avgCacheHitRate'] - (11000 / 30000)) < 1e-4


def test_group_model_snapshots_and_direct_probe_comparison(tmp_path, monkeypatch):
    """Creating groups & models, saving channel snapshots under a specific group/model, and direct Capability Probe comparison."""
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'bench-home'))
    state = BenchBackendState(
        use_live_host=False,
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    api = create_app(state)
    headers = {'X-Bench-Fingerprint': '1'}
    try:
        with TestClient(api) as client:
            # Guard enforced
            assert client.post('/api/fingerprint/groups', json={'name': 'G1'}).status_code == 403

            # Create a group and a model under that group
            rg = client.post('/api/fingerprint/groups', headers=headers, json={'name': 'D1 生产组'})
            assert rg.status_code == 200
            gid = rg.json()['group']['id']

            rm = client.post(f'/api/fingerprint/groups/{gid}/models', headers=headers, json={'name': 'deepseek-v4.1-flash-1214'})
            assert rm.status_code == 200
            mid = rm.json()['model']['id']

            # Duplicate group / model rejected
            assert client.post('/api/fingerprint/groups', headers=headers, json={'name': 'D1 生产组'}).status_code == 422
            assert client.post(f'/api/fingerprint/groups/{gid}/models', headers=headers, json={'name': 'deepseek-v4.1-flash-1214'}).status_code == 422

            # Run 5-check blind identification under that group/model and pin snapshot
            ri = client.post('/api/fingerprint/identify', headers=headers, json={
                'mode': 'http',
                'engine': 'dubias',
                'sixChecks': True,
                'groupId': gid,
                'groupModelId': mid,
                'model': 'deepseek-v4.1-flash-1214',
                'simScenario': 'ds1214_match',
            })
            assert ri.status_code == 200
            run_id = ri.json()['run']['id']
            assert ri.json()['run']['groupName'] == 'D1 生产组'
            assert ri.json()['run']['groupModelName'] == 'deepseek-v4.1-flash-1214'

            rs = client.post('/api/fingerprint/ident-snapshot', headers=headers, json={
                'runId': run_id,
                'groupId': gid,
                'groupModelId': mid,
            })
            assert rs.status_code == 200
            snap = rs.json()['snapshot']
            assert snap['groupId'] == gid and snap['groupModelId'] == mid
            groups_after = rs.json()['overview']['identification']['groups']
            grp_obj = next(g for g in groups_after if g['id'] == gid)
            mdl_obj = next(m for m in grp_obj['models'] if m['id'] == mid)
            assert mdl_obj['snapshot']['runId'] == run_id

            # First Capability Probe run under (gid, mid) immediately compares against the pinned snapshot!
            rp_ok = client.post('/api/fingerprint/probe', headers=headers, json={
                'mode': 'http',
                'suite': 'quick',
                'groupId': gid,
                'groupModelId': mid,
                'model': 'deepseek-v4.1-flash-1214',
                'simulateScenario': 'verified',
            })
            assert rp_ok.status_code == 200
            probe_ok = rp_ok.json()['run']
            assert probe_ok['seed'] == snap['taskSeed']
            cmp_ok = probe_ok['snapshotCompare']
            assert cmp_ok is not None
            assert cmp_ok['groupId'] == gid and cmp_ok['modelId'] == mid
            assert cmp_ok['status'] == 'ok'
            assert cmp_ok['taskPaired']['pairs'] == 4 and cmp_ok['taskPaired']['lost'] == 0

            # Second probe simulating relay swap immediately detects mismatch against the group/model snapshot!
            rp_swap = client.post('/api/fingerprint/probe', headers=headers, json={
                'mode': 'http',
                'suite': 'quick',
                'groupId': gid,
                'groupModelId': mid,
                'model': 'deepseek-v4.1-flash-1214',
                'simulateScenario': 'relay_swap',
            })
            assert rp_swap.status_code == 200
            cmp_swap = rp_swap.json()['run']['snapshotCompare']
            assert cmp_swap['status'] == 'alert'
            assert cmp_swap['modelMatched'] is False

            # Delete model and group cleanly
            assert client.delete(f'/api/fingerprint/groups/{gid}/models/{mid}', headers=headers).status_code == 200
            assert client.delete(f'/api/fingerprint/groups/{gid}', headers=headers).status_code == 200
    finally:
        state.stop()


def test_groups_are_channel_independent(tmp_path, monkeypatch):
    """Groups, models, and snapshots are isolated per channel (provider / CLI / desktop), not shared globally."""
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'bench-home'))
    state = BenchBackendState(
        use_live_host=False,
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    api = create_app(state)
    headers = {'X-Bench-Fingerprint': '1'}
    try:
        with TestClient(api) as client:
            # Same group name "官方订阅" is allowed across different channels, rejected only within the same channel
            r_go = client.post('/api/fingerprint/groups', headers=headers, json={'name': '官方订阅', 'channel': 'http:go'})
            r_d1 = client.post('/api/fingerprint/groups', headers=headers, json={'name': '官方订阅', 'channel': 'http:d1'})
            r_cli = client.post('/api/fingerprint/groups', headers=headers, json={'name': '官方订阅', 'channel': 'cli:codex'})
            assert r_go.status_code == 200 and r_d1.status_code == 200 and r_cli.status_code == 200
            assert client.post('/api/fingerprint/groups', headers=headers, json={'name': '官方订阅', 'channel': 'http:d1'}).status_code == 422

            gid_go = r_go.json()['group']['id']
            gid_d1 = r_d1.json()['group']['id']
            gid_cli = r_cli.json()['group']['id']
            assert r_go.json()['group']['channel'] == 'http:go'
            assert r_d1.json()['group']['channel'] == 'http:d1'
            assert r_cli.json()['group']['channel'] == 'cli:codex'

            # Filtering GET /api/fingerprint/groups by channel returns only that channel's groups
            d1_groups = client.get('/api/fingerprint/groups?channel=http:d1').json()['groups']
            assert [g['id'] for g in d1_groups] == [gid_d1]
            cli_groups = client.get('/api/fingerprint/groups?channel=cli:codex').json()['groups']
            assert [g['id'] for g in cli_groups] == [gid_cli]

            # Add model under http:go group and pin snapshot
            rm_go = client.post(f'/api/fingerprint/groups/{gid_go}/models', headers=headers, json={'name': 'gpt-6.3-astra'})
            assert rm_go.status_code == 200
            mid_go = rm_go.json()['model']['id']

            ri_go = client.post('/api/fingerprint/identify', headers=headers, json={
                'mode': 'http',
                'provider': 'go',
                'engine': 'dubias',
                'groupId': gid_go,
                'groupModelId': mid_go,
                'model': 'gpt-6.3-astra',
                'simScenario': 'gpt63_match',
            })
            assert ri_go.status_code == 200
            run_go = ri_go.json()['run']
            assert run_go['groupId'] == gid_go and run_go['groupChannel'] == 'http:go'

            # Cross-channel snapshot pinning into another channel's group is rejected
            r_cross_snap = client.post('/api/fingerprint/ident-snapshot', headers=headers, json={
                'runId': run_go['id'],
                'channel': 'http:d1',
                'groupId': gid_go,
                'groupModelId': mid_go,
            })
            assert r_cross_snap.status_code == 404

            # Pinning under matching channel http:go succeeds
            rs_go = client.post('/api/fingerprint/ident-snapshot', headers=headers, json={
                'runId': run_go['id'],
                'channel': 'http:go',
                'groupId': gid_go,
                'groupModelId': mid_go,
            })
            assert rs_go.status_code == 200

            # Running a probe on provider='d1' does NOT attach or compare against http:go's group
            rp_d1 = client.post('/api/fingerprint/probe', headers=headers, json={
                'mode': 'http',
                'provider': 'd1',
                'suite': 'quick',
                'groupId': gid_go,
                'groupModelId': mid_go,
                'model': 'gpt-6.3-astra',
                'simulateScenario': 'verified',
            })
            assert rp_d1.status_code == 200
            assert 'groupId' not in rp_d1.json()['run']
            assert 'snapshotCompare' not in rp_d1.json()['run']

            # Legacy group JSON without 'channel' migrates to http:go on reload
            legacy_path = state.model_identifier.groups_store_path
            legacy_data = json.loads(legacy_path.read_text(encoding='utf-8'))
            legacy_data['groups'].append({'id': 'grp-legacy', 'name': '旧版分组', 'models': []})
            legacy_path.write_text(json.dumps(legacy_data, ensure_ascii=False), encoding='utf-8')
            state.model_identifier._load_state()
            migrated = next(g for g in state.model_identifier.list_groups('http:go') if g['id'] == 'grp-legacy')
            assert migrated['channel'] == 'http:go'
    finally:
        state.stop()


def test_l0_and_models_installed_split_desktop_cli(tmp_path):
    """L0 hides uninstalled agents and splits dual-installed Desktop/CLI into independent rows;
    models payload preserves all supported cards while summarizing installed desktop/CLI counts."""
    import model_fingerprint as MF

    eng = MF.PassiveFingerprintEngine(store_path=tmp_path / 'fp.json', is_demo=False)
    cards = [
        {
            'agent': 'codex', 'name': 'Codex', 'installed': True,
            'hasDesktop': True, 'hasCli': True, 'runtimeActive': True,
            'defaultModel': 'gpt-6-luna',
        },
        {
            'agent': 'cursor', 'name': 'Cursor', 'installed': True,
            'hasDesktop': True, 'hasCli': False, 'runtimeActive': False,
            'defaultModel': 'claude-4',
        },
        {
            'agent': 'ollama', 'name': 'Ollama', 'installed': True,
            'hasDesktop': False, 'hasCli': True, 'runtimeActive': False,
            'defaultModel': 'qwen3',
        },
        {
            'agent': 'zcode', 'name': 'ZCode', 'installed': False,
            'hasDesktop': False, 'hasCli': False, 'runtimeActive': False,
            'defaultModel': 'glm-5',
        },
    ]
    ov = eng.build_overview({'agents': []}, {'cards': cards})
    rows = ov['rows']
    keys = [(r['agent'], r['channel'], r['kind'], r['rowKey']) for r in rows]
    assert all(r['agent'] != 'zcode' for r in rows), f'uninstalled agent leaked into L0: {keys}'
    assert keys == [
        ('codex', 'desktop', '桌面端', 'codex:desktop'),
        ('codex', 'cli', 'CLI', 'codex:cli'),
        ('cursor', 'desktop', '桌面端', 'cursor:desktop'),
        ('ollama', 'cli', 'CLI', 'ollama:cli'),
    ]
    assert ov['summary']['totalAgents'] == 4

    state = BenchBackendState(
        use_live_host=False,
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    try:
        mp = state.build_models_payload()
        assert mp['counts']['supported'] >= len(mp['cards'])
        assert mp['counts']['all'] == mp['counts']['desktop'] + mp['counts']['cli']
        assert '已安装' in mp['summary'] and '后台支持' in mp['summary']
        fp = state.build_fingerprint_payload()
        assert all(r['installed'] for r in fp['rows'])
        assert all(r['channel'] in ('desktop', 'cli') for r in fp['rows'])
    finally:
        state.stop()



