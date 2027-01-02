"""Regression contracts for explicit selection, viable retests, process receipts and installed mode."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

import fingerprint_budget as B
import fingerprint_cli as CLI
import fingerprint_history as H
import fingerprint_orchestrator as O
import fingerprint_report as R
import fingerprint_verify as FV
import probe_runner as PB
import provider_presets as providers
from tests_service_api import backend, issue, post
from tests_service_execution import completion, run, server
from tests_service_foundations import LOCAL, MODEL, owner

ROOT = Path(__file__).resolve().parent
JOINT = 'claude-sonnet-4.6'
WORD_ONLY = 'anthropic/claude-opus-4'


@pytest.mark.parametrize('engine', ['auto', 'both'])
def test_explicit_opt_out_dominates_deep_engine(owner, engine):
    cfg = dict(model=JOINT, endpoint=LOCAL, preset='deep', engine=engine)
    before = O.plan(owner, dict(cfg, distribution=True)).public
    after = O.plan(owner, dict(cfg, distribution=False)).public
    assert before['parts']['distribution'] == 80
    assert after['parts']['distribution'] == 0 and after['design']['wordCells'] == []
    assert after['engine'] == 'dubias' and after['design']['numbers'] == 18
    assert before['budget']['maximum'] - after['budget']['maximum'] == 80
    assert before['planId'] != after['planId']


def test_no_disabled_words_in_collector_or_retest(owner):
    doc = run(owner, model=JOINT, preset='deep', distribution=False)
    for _ in range(2):
        assert not doc['result']['distribution']['enabled']
        assert not any(e['section'] == 'distribution' for e in doc['evidence']['ledger']['entries'])
        rid = doc['evidence']['id']
        recipe = H.recipe(owner, rid)['parameters']
        assert recipe['distribution'] is False
        if doc['evidence']['plan']['intent'] == 'repeat':
            break
        doc = run(owner, options=recipe, parentId=rid, intent='repeat')


def test_word_only_explicit_conflict_does_not_silently_switch_engines(owner):
    cfg = dict(model=WORD_ONLY, preset='quick')
    automatic = O.plan(owner, cfg).public
    assert automatic['parts']['distribution'] == 20 and automatic['flags']['distribution']
    for engine in ('auto', 'pamela'):
        with pytest.raises(ValueError, match='短回答'):
            O.plan(owner, dict(cfg, engine=engine, distribution=False))


@pytest.mark.parametrize('intent', ['missing', 'version', 'routing'])
def test_underfunded_numeric_retest_does_not_issue_a_grant(backend, intent):
    client, state = backend
    first = post(client, 'run', issue(client, dict(model=MODEL, demo=True, maxRequests=3)))['report']
    rid = first['evidence']['id']
    assert first['result']['valid'] == 3 and first['result']['numericPlanned'] == 6
    p = dict(post(client, 'recipe', dict(id=rid))['parameters'], parentId=rid, intent=intent)
    grants = set(state._service_plans)
    rejected = post(client, 'plan', p, status=422)
    assert '至少 6 次' in rejected['detail']
    preview = post(client, 'plan', dict(p, previewBudget=True))
    assert preview['budgetBlocked'] and preview['minimum'] == 6 and preview['limit'] == 3
    assert 'authorization' not in preview and set(state._service_plans) == grants
    fresh = issue(client, dict(p, maxRequests=6))
    post(client, 'run', dict(fresh, maxRequests=7), status=422)
    resp = post(client, 'run', issue(client, dict(p, maxRequests=6)))
    merged = resp['report']
    child = resp['batch']
    assert resp['mergedInto'] == rid and merged['evidence']['id'] == rid
    assert child['result']['valid'] == 6 and child['evidence']['plan']['parentId'] == rid
    assert child['evidence']['ledger']['simulated'] == 6 and FV.verify(child)['L2']
    assert merged['result']['valid'] == 6 and merged['supplements']['count'] == 1
    assert post(client, 'report', dict(id=rid))['report'] == merged
    assert post(client, 'report', dict(id=rid, raw=True))['report'] == first
    assert post(client, 'verify', dict(id=rid))['batchesVerified'] == 2


@pytest.mark.parametrize('settings,minimum', [
    (dict(preset='quick', identity=False, tokenizer=True), 11),
    (dict(preset='quick', model=WORD_ONLY), 20),
    (dict(preset='quick', identity=False, context=True, selectedPollution=['c5_canary']), 2),
])
def test_incomplete_atomic_groups_require_viable_budget_before_retry(owner, settings, minimum):
    first = run(owner, options=settings, maxRequests=1)
    rid = first['evidence']['id']
    p = dict(H.recipe(owner, rid)['parameters'], parentId=rid, intent='missing')
    with pytest.raises(ValueError, match=f'至少 {minimum} 次'):
        O.plan(owner, p)
    assert O.plan(owner, dict(p, maxRequests=minimum)).public['budget']['limit'] == minimum


def test_retest_inherits_limits_without_client_recipe_and_skips_partial_next_group(owner):
    first = run(owner, maxRequests=3, maxSeconds=75, maxOutputTokens=200000)
    p = dict(model=MODEL, parentId=first['evidence']['id'], intent='missing')
    with pytest.raises(ValueError, match='至少 6 次'):
        O.plan(owner, p)
    second = run(owner, options=p, maxRequests=7)
    raw = second['evidence']
    assert raw['plan']['parts']['tokenizer'] == 11 and raw['plan']['budget']['seconds'] == 75
    assert raw['plan']['budget']['maxOutputTokens'] == 200000
    assert raw['ledger']['simulated'] == 6 and raw['ledger']['stop'] == 'budget'
    assert not any(x['section'] == 'tokenizer' for x in raw['ledger']['entries'])


def test_missing_executable_is_not_a_process_or_a_provider_call(owner, monkeypatch):
    monkeypatch.setattr(PB, '_resolve_cli_exe', lambda _: None)
    monkeypatch.setattr(CLI, 'run', lambda *a, **kw: pytest.fail('no child permitted'))
    doc = run(owner, mode='cli', cliAgent='codex', preset='quick', live=True)
    ledger = doc['evidence']['ledger']
    assert ledger['attempts'] == 3 and ledger['cliLaunches'] == 0
    assert ledger['cliNotStarted'] == 3 and ledger['cliResponses'] == 0
    assert all(a['cliStarted'] is False for a in ledger['entries'])
    assert 'CLI 启动 0 次' in doc['text'] and '启动前失败 3 次' in doc['text']
    assert FV.verify(doc)['transmissions'] is None
    altered = deepcopy(doc['evidence'])
    altered['ledger']['cliLaunches'] = 3
    with pytest.raises(ValueError):
        FV.verify(R.build(altered))


@pytest.mark.parametrize('outcome', ['success', 'exit', 'missing', 'timeout'])
def test_gate_receipt_counts_target_not_helper(tmp_path, outcome):
    # Only an isolated Python child; no installed model CLI or real token.
    meter = B.Meter(B.options({}, 1))
    def invoke(**opts):
        script = {'success': "print('ok')", 'exit': 'raise SystemExit(7)',
                  'timeout': 'import time;time.sleep(5)', 'missing': ''}[outcome]
        cmd = [sys.executable, '-I', '-c', script] if script else [str(tmp_path / 'missing.exe')]
        proc = CLI.run(cmd, None, opts['timeout'], None, {}, on_launch=opts['on_launch'])
        if proc.returncode:
            raise RuntimeError('nonzero')
        return dict(text=proc.stdout)
    with B.track('reasoning'):
        if outcome == 'success':
            meter.call(invoke, 'test', cli_agent='test', timeout=3)
        else:
            with pytest.raises((RuntimeError, OSError, subprocess.TimeoutExpired)):
                meter.call(invoke, 'test', cli_agent='test', timeout=1)
    ledger = meter.snapshot()
    assert ledger['cliLaunches'] == int(outcome != 'missing')
    assert ledger['cliNotStarted'] == int(outcome == 'missing')
    assert ledger['cliResponses'] == int(outcome == 'success')
    assert not ledger['cliLaunchUnknown']


@pytest.mark.parametrize('readme', ['README.md', 'README.en.md'])
def test_installed_discovery_documented_separately_from_smoke(readme):
    text = (ROOT / readme).read_text(encoding='utf8')
    assert '纯净离线模式启动' not in text
    assert 'without demo fixtures or host scanning' not in text
    assert '--installed' in text and '--demo' in text and 'local agent discovery' in text.lower()


@pytest.mark.parametrize('args,discover', [(['--installed'], True), (['--installed', '--smoke'], False),
                                            (['--demo'], False), (['--live'], True)])
def test_launcher_discovery_contract_without_reading_the_host(tmp_path, monkeypatch, args, discover):
    import backend_server as server
    import run_demo
    class Stop(Exception):
        pass
    boot = Mock(side_effect=Stop)
    monkeypatch.setattr(server, 'BenchBackendState', boot)
    monkeypatch.setattr(run_demo, 'DEMO', tmp_path)
    monkeypatch.setattr(sys, 'argv', ['run_demo.py', *args])
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path))
    monkeypatch.setenv('AGENT_BENCH_PROVIDERS_FILE', str(tmp_path / 'providers.json'))
    with pytest.raises(Stop):
        run_demo.main()
    assert boot.call_args.kwargs['installed'] is ('--installed' in args)
    assert boot.call_args.kwargs['use_live_host'] is discover


def test_four_saved_channels_are_bound_to_their_own_grant_and_history(backend, server, tmp_path, monkeypatch):
    """Use real profile persistence and HTTP, without reading the user's profiles or keychain."""
    client, state = backend
    url, srv, calls = server
    monkeypatch.setattr(providers, 'STORE_PATH', tmp_path / 'providers.json')
    for method in ('_vault_read', '_vault_write', '_vault_delete'):
        monkeypatch.setattr(providers, method, lambda *args: pytest.fail('unexpected keychain access'))
    monkeypatch.setattr(state, 'use_live_host', True)
    monkeypatch.setattr(state, 'is_capture', False)
    cases = [('openai', 'stop', '/chat/completions'), ('responses', 'completed', '/responses'),
             ('anthropic', 'end_turn', '/messages'), ('gemini', 'STOP', ':generateContent')]
    profiles = {}
    for protocol, _, _ in cases:
        cfg = dict(action='save', name='Test ' + protocol, endpoint=url + '/' + protocol + '/v1')
        profiles[protocol] = providers.custom_settings(cfg, live=True)['profile']['id']
    assert len(set(profiles.values())) == 4
    channels = set()
    for protocol, reason, suffix in cases:
        params = dict(mode='http', protocol=protocol, providerId=profiles[protocol], model=MODEL,
                      preset='quick', identity=False, reasoning=True, maxRequests=1)
        before = len(calls)
        srv.reply = 200, completion(protocol, reason)
        grant = issue(client, params)
        other = next(pid for pid in profiles.values() if pid != params['providerId'])
        providers.custom_settings(dict(action='select', id=other), live=True)
        post(client, 'run', dict(grant, providerId=other), status=422)
        assert len(calls) == before
        doc = post(client, 'run', issue(client, params))['report']
        assert len(calls) == before + 1
        path, _ = calls[-1]
        assert path.startswith('/v1/' + protocol + '/') and path.endswith(suffix)
        check = FV.verify(doc)
        assert check['L2'] and check['source'] == 'loopback' and check['transmissions'] == 1
        raw = doc['evidence']
        assert raw['ledger']['entries'][0]['status'] == 'ok'
        channel = raw['plan']['binding']['channelId']
        channels.add(channel)
        history = H.history(state.model_identifier, dict(channelId=channel))
        assert [row['id'] for row in history['items']] == [raw['id']]
        if protocol == 'responses':
            srv.reply = 429, dict(error='rate limited')
            limited = post(client, 'run', issue(client, dict(params, maxRequests=3, concurrency=1)))['report']
            assert limited['evidence']['ledger']['stop'] == 'rate_limit'
            assert FV.verify(limited)['transmissions'] == 1
            assert len(calls) == before + 2 and calls[-1][0] == path
    assert len(channels) == 4


def test_verifier_and_audit_reference_reuse_kernel_and_invalidate_on_bank_swap(owner):
    import audit_risk as AR
    import version_verifier as VV

    det = owner.dubias
    v1 = VV.Verifier(det)
    v2 = VV.Verifier(det)
    assert v1.kernel is det._ensure_kernel() and v2.kernel is v1.kernel
    ref1 = v1.reference(MODEL)
    ref2 = v2.reference(MODEL)
    assert ref1 is ref2 and not ref1.flags.writeable

    r1 = AR.Reference(v1)
    m1 = r1.model(MODEL)
    p1 = r1.pair(MODEL, 'deepseek-v4.1-flash-1017')
    p1['groups'].append(999)
    r2 = AR.Reference(v2)
    assert r2.model(MODEL)[0] is m1[0] and not m1[0].flags.writeable
    p2 = r2.pair(MODEL, 'deepseek-v4.1-flash-1017')
    assert len(p2['groups']) == 2

    # Replacing detector._artifact invalidates derived caches immediately
    old_art = det._artifact
    det._artifact = dict(old_art)
    try:
        refs_cache, models_cache, pairs_cache = det._derived_caches(det._artifact)
        assert not refs_cache and not models_cache and not pairs_cache
    finally:
        det._artifact = old_art


def test_registry_inventory_and_model_profiles_caches_stay_isolated(owner):
    import fingerprint_registry as Registry
    import model_profiles as MP

    p1 = MP.resolve_profile(MODEL)
    p1['capabilities']['image'] = 'none'
    assert MP.resolve_profile(MODEL)['capabilities']['image'] != 'none'

    l1 = MP.list_profiles()
    l1['profiles'][0]['id'] = 'mutated'
    assert MP.list_profiles()['profiles'][0]['id'] != 'mutated'

    inv1 = Registry.inventory(owner)
    inv2 = Registry.inventory(owner)
    assert inv1 == inv2
    owner.custom_models['local/test-cache-check'] = {
        'label': 'custom-check', 'enrolledAt': '2026-12-28T00:00:00+08:00',
        'cells': {'a': {'counts': {'x': 1}}}, 'channelId': 'ch1',
    }
    try:
        inv3 = Registry.inventory(owner)
        assert len(inv3['records']) == len(inv1['records']) + 1
    finally:
        owner.custom_models.pop('local/test-cache-check', None)


def test_tls_ssl_context_cache_respects_monkeypatch(monkeypatch):
    import tls_http as TLS

    ctx1, kind1 = TLS.build_ssl_context()
    ctx2, kind2 = TLS.build_ssl_context()
    assert ctx1 is ctx2 and kind1 == kind2
    sentinel = object()
    monkeypatch.setattr(TLS, '_build_truststore_context', lambda: sentinel)
    ctx3, kind3 = TLS.build_ssl_context()
    assert ctx3 is sentinel and kind3 == 'truststore'


def _set_only_https_proxy(monkeypatch, port):
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
                'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('HTTPS_PROXY', f'http://127.0.0.1:{port}')


def test_https_proxy_tunnel_preserves_tls_timeout_and_wire_state(monkeypatch):
    """_TimedReader's 50ms cancel poll during CONNECT must not truncate TLS handshake timeout or mark wire='writing'."""
    import json
    import socket
    import threading
    import time
    import tls_http as TLS

    def run_mock_proxy(handler):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(('127.0.0.1', 0))
        port = srv.getsockname()[1]
        srv.listen(4)
        srv.settimeout(3.0)
        done = threading.Event()
        def serve():
            try:
                conn, _ = srv.accept()
                with conn:
                    conn.settimeout(3.0)
                    handler(conn, done)
            except OSError:
                pass
            finally:
                srv.close()
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        return port, done, t

    # Case 1: Slow TLS handshake (> 50ms) through HTTP CONNECT proxy must NOT hit 50ms TimeoutError,
    # and failure during handshake must report wireState='connecting' (not 'writing').
    def slow_eof(conn, done):
        req = conn.recv(4096)
        assert req.startswith(b'CONNECT ')
        conn.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
        assert conn.recv(4096)  # TLS ClientHello
        done.wait(0.16)

    port, done, thread = run_mock_proxy(slow_eof)
    _set_only_https_proxy(monkeypatch, port)
    m = B.Meter(B.options({}, 1))
    try:
        with pytest.raises(PB.ProbeTransportError):
            m.call(PB._http_call, 'proxy_tls', protocol='openai', model=MODEL,
                   endpoint='https://example.invalid/v1', api_key='', timeout=2.0)
        assert m.entries[0]['status'] == 'transport'
        assert m.entries[0]['wireState'] == 'connecting'
        assert m.entries[0]['elapsedMs'] >= 130
    finally:
        done.set()
        thread.join(2.0)

    # Case 2: Explicit short attempt timeout is still enforced on TLS handshake through proxy.
    def stalled_tls(conn, done):
        conn.recv(4096)
        conn.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
        conn.recv(4096)
        done.wait(1.5)

    port, done, thread = run_mock_proxy(stalled_tls)
    _set_only_https_proxy(monkeypatch, port)
    m = B.Meter(B.options({}, 1))
    try:
        with pytest.raises(TimeoutError):
            m.call(PB._http_call, 'proxy_deadline', protocol='openai', model=MODEL,
                   endpoint='https://example.invalid/v1', api_key='', timeout=0.22)
        assert m.entries[0]['status'] == 'timeout'
        assert m.entries[0]['wireState'] == 'connecting'
        assert 150 <= m.entries[0]['elapsedMs'] < 900
    finally:
        done.set()
        thread.join(2.0)

    # Case 3: Cancellation while proxy stalls before 200 Connection Established still responds quickly.
    def stalled_connect(conn, done):
        conn.recv(4096)
        done.wait(1.5)

    port, done, thread = run_mock_proxy(stalled_connect)
    _set_only_https_proxy(monkeypatch, port)
    m = B.Meter(B.options({}, 1))
    timer = threading.Timer(0.08, m.cancel.set)
    timer.start()
    try:
        with pytest.raises(TLS.ProbeCancelled):
            m.call(PB._http_call, 'proxy_cancel', protocol='openai', model=MODEL,
                   endpoint='https://example.invalid/v1', api_key='', timeout=2.0)
        assert m.entries[0]['status'] == 'cancelled'
        assert m.entries[0]['wireState'] == 'connecting'
        assert m.entries[0]['elapsedMs'] < 500
    finally:
        timer.cancel()
        done.set()
        thread.join(2.0)

    # Case 4: End-to-end HTTPS POST through CONNECT proxy with > 50ms handshake completes cleanly.
    payload = json.dumps(completion('openai', 'stop')).encode('utf-8')
    observed_timeouts = []

    class HandshakeCheckingSSLContext:
        def wrap_socket(self, sock, server_hostname=None):
            observed_timeouts.append(sock.gettimeout())
            assert sock.recv(4) == b'TLS!'  # Would raise TimeoutError if sock stayed at 50ms!
            return sock

    def full_proxy(conn, done):
        req = conn.recv(4096)
        assert req.startswith(b'CONNECT example.invalid:443 ')
        conn.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
        done.wait(0.12)
        conn.sendall(b'TLS!')
        raw = b''
        while b'\r\n\r\n' not in raw:
            chunk = conn.recv(4096)
            if not chunk:
                return
            raw += chunk
        head, body = raw.split(b'\r\n\r\n', 1)
        cl = 0
        for line in head.decode('latin-1').splitlines()[1:]:
            if line.lower().startswith('content-length:'):
                cl = int(line.split(':', 1)[1].strip())
        while len(body) < cl:
            chunk = conn.recv(4096)
            if not chunk:
                break
            body += chunk
        resp = (
            b'HTTP/1.1 200 OK\r\n'
            b'Content-Type: application/json\r\n'
            + f'Content-Length: {len(payload)}\r\n'.encode('ascii')
            + b'Connection: close\r\n\r\n'
            + payload
        )
        conn.sendall(resp)

    port, done, thread = run_mock_proxy(full_proxy)
    _set_only_https_proxy(monkeypatch, port)
    monkeypatch.setattr(TLS, 'build_ssl_context', lambda: (HandshakeCheckingSSLContext(), 'mock'))
    m = B.Meter(B.options({}, 1))
    try:
        res = m.call(PB._http_call, 'proxy_ok', protocol='openai', model=MODEL,
                     endpoint='https://example.invalid/v1', api_key='', timeout=3.0)
        assert res['responseStatus'] == 'ok' and res['text'] == 'OK'
        assert observed_timeouts and observed_timeouts[0] > 1.0
        assert m.entries[0]['status'] == 'ok'
        assert m.entries[0]['httpStatus'] == 200
        assert m.entries[0]['wireState'] == 'sent'
    finally:
        done.set()
        thread.join(2.0)


def test_b03_five_invalidation_triggers_return_422_plan_diff_and_zero_outbound(backend, tmp_path, monkeypatch):
    """All 5 invalidation triggers (custom save/delete, models catalog change, bank update/rollback,
    profiles override) invalidate old authorizations and return 422 + structured planDiff with 0 outbound calls."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    import threading
    import time

    client, state = backend
    HEAD = {'X-Bench-Fingerprint': '1'}
    outbound = []
    monkeypatch.setattr(PB, '_http_call', lambda **kw: outbound.append(kw) or {'text': 'OK'})
    monkeypatch.setattr(providers, 'STORE_PATH', tmp_path / 'providers.json')
    for method in ('_vault_read', '_vault_write', '_vault_delete'):
        monkeypatch.setattr(providers, method, lambda *a: pytest.fail('unexpected keychain access'))

    # 1) custom save & delete -> provider_changed
    monkeypatch.setattr(state, 'use_live_host', True)
    monkeypatch.setattr(state, 'is_capture', False)
    r_save = client.post('/api/fingerprint/custom', headers=HEAD, json={
        'action': 'save', 'name': 'Test Node', 'endpoint': 'http://127.0.0.1:19901/v1',
    })
    assert r_save.status_code == 200
    pid = r_save.json()['profile']['id']
    params_live = dict(mode='http', protocol='openai', providerId=pid, model=MODEL,
                       preset='quick', identity=False, reasoning=True, maxRequests=1)
    g1 = issue(client, params_live)
    # Edit provider -> invalidates g1
    r_save2 = client.post('/api/fingerprint/custom', headers=HEAD, json={
        'action': 'save', 'id': pid, 'name': 'Test Node v2', 'endpoint': 'http://127.0.0.1:19902/v1',
    })
    assert r_save2.status_code == 200
    pid2 = r_save2.json()['profile']['id']
    err1 = post(client, 'run', g1, status=422)
    assert err1['code'] == 'authorization_invalidated'
    assert 'provider_changed' in err1['reasonCodes']
    assert err1['planDiff']['changed'] is True and err1['planDiff']['reasons']
    assert isinstance(err1['detail'], str) and err1['detail']

    g1b = issue(client, dict(params_live, providerId=pid2))
    assert client.post('/api/fingerprint/custom', headers=HEAD, json={'action': 'delete', 'id': pid2}).status_code == 200
    err1b = post(client, 'run', g1b, status=422)
    assert err1b['code'] == 'authorization_invalidated'
    assert 'provider_changed' in err1b['reasonCodes']

    # Back to capture loopback mode for catalog / bank / profile tests
    monkeypatch.setattr(state, 'use_live_host', False)
    monkeypatch.setattr(state, 'is_capture', True)

    # 2) models catalog change -> catalog_changed
    cat_mode = {'audio': True}
    class CatalogSrv(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            mods = ['text', 'image', 'audio', 'file'] if cat_mode['audio'] else ['text', 'image']
            body = json.dumps({'data': [{'id': 'gpt-6.3-astra', 'input_modalities': mods}]}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    with ThreadingHTTPServer(('127.0.0.1', 0), CatalogSrv) as srv:
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            ep = f'http://127.0.0.1:{srv.server_port}/v1'
            assert client.post('/api/fingerprint/models', headers=HEAD, json={'protocol': 'openai', 'endpoint': ep}).status_code == 200
            p_cat = dict(mode='http', protocol='openai', endpoint=ep, model='gpt-6.3-astra',
                         preset='quick', identity=False, media=True)
            g2 = issue(client, p_cat)
            cat_mode['audio'] = False
            assert client.post('/api/fingerprint/models', headers=HEAD, json={'protocol': 'openai', 'endpoint': ep}).status_code == 200
            err2 = post(client, 'run', g2, status=422)
            assert err2['code'] == 'authorization_invalidated'
            assert 'catalog_changed' in err2['reasonCodes']
            assert err2['planDiff']['changed'] is True
        finally:
            srv.shutdown()
            th.join(3)

    # 3) bank/update -> reference_changed
    monkeypatch.setattr(state.model_identifier, 'update_dubias_bank', lambda **kw: {'ok': True, 'updated': True})
    p_loop = dict(mode='http', endpoint=LOCAL, model=MODEL, preset='quick', identity=False, reasoning=True)
    g3 = issue(client, p_loop)
    assert client.post('/api/fingerprint/bank/update', headers=HEAD, json={}).status_code == 200
    err3 = post(client, 'run', g3, status=422)
    assert err3['code'] == 'authorization_invalidated'
    assert 'reference_changed' in err3['reasonCodes']
    assert err3['planDiff']['changed'] is True

    # 4) bank/rollback -> reference_changed
    monkeypatch.setattr(state.model_identifier, 'rollback_dubias_bank', lambda: {'ok': True, 'rolledBack': True})
    g4 = issue(client, p_loop)
    assert client.post('/api/fingerprint/bank/rollback', headers=HEAD, json={}).status_code == 200
    err4 = post(client, 'run', g4, status=422)
    assert err4['code'] == 'authorization_invalidated'
    assert 'reference_changed' in err4['reasonCodes']

    # 5) profiles/override -> profile_changed
    g5 = issue(client, dict(mode='http', endpoint=LOCAL, model='gpt-6.3-astra', preset='quick', identity=False, media=True))
    ov_res = client.post('/api/fingerprint/profiles/override', headers=HEAD, json={
        'profileId': 'gpt-6.3-astra', 'disabledProbes': ['audio'],
    })
    assert ov_res.status_code == 200
    err5 = post(client, 'run', g5, status=422)
    assert err5['code'] == 'authorization_invalidated'
    assert 'profile_changed' in err5['reasonCodes']

    # 6) plan_drifted when payload changes after plan issue
    g6 = issue(client, p_loop)
    err6 = post(client, 'run', dict(g6, maxRequests=1), status=422)
    assert err6['code'] == 'plan_drifted'
    assert 'budget_changed' in err6['reasonCodes']
    assert err6['planDiff']['changed'] is True

    assert outbound == []


def test_b03_duplicate_client_attempt_id_dedup_and_last_completed_ttl(backend, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time

    client, state = backend
    entered, release = threading.Event(), threading.Event()
    calls = []

    def slow_call(**kw):
        calls.append(kw['model'])
        entered.set()
        release.wait(10)
        return dict(text='OK', promptTokens=10, completionTokens=2)

    monkeypatch.setattr(PB, '_http_call', slow_call)
    p = issue(client, dict(mode='http', endpoint=LOCAL, model=MODEL, preset='quick',
                           identity=False, reasoning=True, maxRequests=1, concurrency=1))
    attempt_id = 'attempt-dedup-test-001'
    req_payload = dict(p, clientAttemptId=attempt_id)

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(post, client, 'run', req_payload)
        try:
            assert entered.wait(10)
            dup_inflight = post(client, 'run', req_payload, status=409)
            assert dup_inflight['code'] == 'duplicate_submit'
            assert dup_inflight['progress']['active'] is True
        finally:
            release.set()
        first_res = fut.result(timeout=15)

    assert len(calls) == 1
    rid = first_res['report']['evidence']['id']
    # Sequential duplicate submit within 120s must ALSO return duplicate_submit without rerunning
    dup_after = post(client, 'run', req_payload, status=409)
    assert dup_after['code'] == 'duplicate_submit'
    assert dup_after['reportId'] == rid
    assert len(calls) == 1

    # lastCompleted is retained for 15 minutes and disappears after expiry
    prog = post(client, 'progress')['progress']
    assert prog['active'] is False and prog['lastCompleted']['reportId'] == rid
    with state._lock:
        lc_obj, _ = state._last_fp_completed
        state._last_fp_completed = (lc_obj, time.monotonic() - 1.0)
    prog_expired = post(client, 'progress')['progress']
    assert prog_expired == {'active': False}

