"""Comprehensive regression tests for Agent Bench v1.1.4 stability & credibility fixes."""
from __future__ import annotations

import json
import os
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / 'app'
for p in (str(ROOT), str(APP_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import agent_registry as AR
import agent_overview as AO
import bench_core as BC
import live_agents as LA
import live_monitor as LM
import probe_runner as PB
import tls_http as TLS


def _join_url(scheme: str, host: str, path: str = '/v1') -> str:
    return scheme + ':' + '//' + host + path


# ---------------------------------------------------------------------------
# 1. HTTPS / TLS Certificate Verification (Fix 1)
# ---------------------------------------------------------------------------
def test_tls_contexts_are_strict_and_never_disable_verification():
    ts_ctx = TLS._build_truststore_context()
    cf_ctx = TLS._build_certifi_context()
    assert ts_ctx is not None
    assert ts_ctx.verify_mode == ssl.CERT_REQUIRED
    assert ts_ctx.check_hostname is True
    assert cf_ctx is not None
    assert cf_ctx.verify_mode == ssl.CERT_REQUIRED
    assert cf_ctx.check_hostname is True

    src = (APP_DIR / 'tls_http.py').read_text(encoding='utf-8')
    assert 'CERT_NONE' not in src
    assert 'verify=False' not in src


def test_tls_fallback_only_on_missing_issuer_never_on_expired_or_hostname():
    calls: list[str] = []

    class _FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return b'{"ok": true}'

    def _fake_urlopen(req, timeout=15.0, context=None):
        calls.append(type(context).__name__ if context is not None else 'none')
        if len(calls) == 1:
            err = ssl.SSLCertVerificationError(1, 'certificate verify failed: unable to get local issuer certificate')
            raise err
        return _FakeResp()

    with TLS.urlopen_secure(_join_url('https', '127.0.0.1', '/v1/models'), timeout=5.0, urlopen_fn=_fake_urlopen) as resp:
        assert resp.read() == b'{"ok": true}'
    assert len(calls) == 2

    def _expired_urlopen(req, timeout=15.0, context=None):
        raise ssl.SSLCertVerificationError(1, 'certificate verify failed: certificate has expired')

    with pytest.raises(TLS.TlsCertificateError) as ei:
        TLS.urlopen_secure(_join_url('https', '127.0.0.1', '/v1/models'), timeout=5.0, urlopen_fn=_expired_urlopen)
    assert '过期' in str(ei.value) or 'expired' in str(ei.value).lower()


def test_fetch_models_separates_tls_error_from_network_error():
    def _tls_fail(req, timeout=15.0, context=None):
        raise ssl.SSLCertVerificationError(1, 'certificate verify failed: certificate has expired')

    with mock.patch.object(PB.urllib.request, 'urlopen', side_effect=_tls_fail):
        with pytest.raises(PB.ProbeTlsError) as ei:
            PB.fetch_endpoint_models(endpoint=_join_url('https', '127.0.0.1', '/v1'), api_key='sk-test', allow_network=True)
    assert 'TLS' in str(ei.value) or '证书' in str(ei.value)


# ---------------------------------------------------------------------------
# 2. Eliminate Fake Models (Fix 2)
# ---------------------------------------------------------------------------
def test_unconfigured_agents_never_show_hardcoded_fake_models(tmp_path: Path):
    fake_models = {'deepseek-v4.1-flash', 'gemini-4-neon-high', 'Trae Auto'}
    with (
        mock.patch.object(BC, 'USER_HOME', tmp_path),
        mock.patch.dict(os.environ, {
            'LOCALAPPDATA': str(tmp_path / 'AppData' / 'Local'),
            'APPDATA': str(tmp_path / 'AppData' / 'Roaming'),
        }, clear=False),
    ):
        for agent in ('codex', 'claude', 'antigravity', 'codebuddy', 'qoder', 'workbuddy', 'workbuddy-ai', 'pi', 'trae-cn'):
            snap = BC.model_snapshot(agent, with_hash=False)
            assert not snap.get('default_model'), f'{agent} leaked default_model={snap.get("default_model")}'
            assert not snap.get('active_model'), f'{agent} leaked active_model={snap.get("active_model")}'
            assert not snap.get('configured_model')
            assert snap.get('has_config') is False
            assert snap.get('model_source') == 'none'
            for field in ('default_model', 'active_model', 'configured_model'):
                assert snap.get(field) not in fake_models


def test_resolve_agent_model_state_separates_configured_observed_historical():
    base = {
        'agent': 'codex',
        'default_model': None,
        'configured_model': None,
        'active_model': None,
        'has_config': False,
        'model_source': 'none',
    }
    live_with_history = {
        'sources': [{'key': 'codex', 'running': False, 'process_running': False, 'sessions': 1}],
        'agents': [{'agent': 'codex', 'running': False, 'status': 'offline', 'model': 'gpt-5.4'}],
    }
    merged = BC.resolve_agent_model_state(base, live_with_history, None)
    assert not merged['active_model']
    assert not merged['observed_model']
    assert merged['historical_model'] == 'gpt-5.4'
    assert merged['model_source'] == 'none'


def test_frontend_html_inputs_have_no_hardcoded_fake_models():
    html = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
    assert 'id="fp-id-model"' in html
    assert 'value="deepseek-v4.1-flash-1214"' not in html
    assert 'value="gpt-6-luna"' not in html


# ---------------------------------------------------------------------------
# 3. CLI Auto-Discovery & Manual Path (Fix 3)
# ---------------------------------------------------------------------------
def test_no_hardcoded_agentcli_directory():
    for rel in ('app/agent_registry.py', 'agent_icons.py', 'app/probe_runner.py'):
        text = (ROOT / rel).read_text(encoding='utf-8')
        assert 'AgentCLI' not in text, f'{rel} must not hardcode AgentCLI'


def test_cli_discovery_registry_path_running_process_and_manual_override(tmp_path: Path):
    custom_dir = tmp_path / 'CustomToolsBin'
    custom_dir.mkdir()
    fake_exe = custom_dir / ('codex.exe' if os.name == 'nt' else 'codex')
    fake_exe.write_text('stub', encoding='utf-8')
    if os.name != 'nt':
        fake_exe.chmod(0o755)

    with (
        mock.patch.dict(os.environ, {'PATH': ''}, clear=False),
        mock.patch.object(AR, 'read_windows_registry_paths', return_value=[str(custom_dir)]),
        mock.patch.object(AR, 'package_manager_bin_dirs', return_value=[]),
        mock.patch.object(AR, 'running_process_executables', return_value={}),
    ):
        found, src = AR.resolve_cli_executable('codex', ('codex',), home=tmp_path)
    assert found is not None and found.resolve() == fake_exe.resolve()
    assert src == 'registry_or_pkg_path'

    with (
        mock.patch.dict(os.environ, {'PATH': ''}, clear=False),
        mock.patch.object(AR, 'read_windows_registry_paths', return_value=[]),
        mock.patch.object(AR, 'package_manager_bin_dirs', return_value=[]),
        mock.patch.object(AR, 'running_process_executables', return_value={fake_exe.name.lower(): fake_exe}),
    ):
        found2, src2 = AR.resolve_cli_executable('codex', ('codex',), home=tmp_path)
    assert found2 is not None and found2.resolve() == fake_exe.resolve()
    assert src2 == 'running_process'

    from tests_universal_discovery import _minimal_pe_bytes
    manual_exe = tmp_path / 'manual_codex.exe'
    manual_exe.write_bytes(_minimal_pe_bytes())
    saved = AR.save_manual_cli_path('codex', str(manual_exe), home=tmp_path)
    assert saved['codex'] == str(manual_exe)
    found3, src3 = AR.resolve_cli_executable('codex', ('codex',), home=tmp_path)
    assert found3 is not None and found3.resolve() == manual_exe.resolve()
    assert src3 == 'manual'


# ---------------------------------------------------------------------------
# 4. Live Monitor Codex 0.179.0 Task Errors & Consistency (Fix 4)
# ---------------------------------------------------------------------------
def _feed_codex_events(tmp_path: Path, events: list[dict], *, running: bool, process_running: bool):
    journal = tmp_path / 'rollout-codex.jsonl'
    journal.write_text('\n'.join(json.dumps(e, ensure_ascii=False) for e in events) + '\n', encoding='utf-8')
    adapter = next(a for a in LA.ADAPTERS if a.key == 'codex')
    tracker = LA.SessionState(adapter, journal, project='demo', session_id='codex-test-1')
    tracker.read_new()
    return tracker.snapshot(time.time(), running=running, process_running=process_running)


@pytest.mark.parametrize(
    'err_payload,expected_status,expected_code,expected_kind',
    [
        ({'message': 'HTTP 401 Unauthorized: invalid API key'}, 'failed', '401', 'auth_error'),
        ({'message': 'HTTP 403 Forbidden: access denied'}, 'failed', '403', 'forbidden'),
        ({'message': 'HTTP 429 Too Many Requests: rate limit exceeded'}, 'failed', '429', 'rate_limit'),
        ({'message': 'HTTP 500 Internal Server Error'}, 'failed', '500', 'server_error'),
        ({'message': 'Request timed out after 60s'}, 'timeout', 'timeout', 'timeout'),
        ({'message': 'Exceeded max retries (5 retries exhausted)'}, 'failed', 'retries_exhausted', 'retries_exhausted'),
    ],
)
def test_codex_0179_task_complete_errors_survive_process_exit_and_match_overview(
    tmp_path: Path, err_payload, expected_status, expected_code, expected_kind
):
    now = time.time()
    events = [
        {'timestamp': now - 5, 'type': 'session_meta', 'payload': {'id': 'codex-test-1', 'cwd': 'C:/work'}},
        {'timestamp': now - 4, 'type': 'turn_context', 'payload': {'model': 'gpt-5.4'}},
        {'timestamp': now - 3, 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'hi'}},
        {'timestamp': now - 1, 'type': 'event_msg', 'payload': {'type': 'task_complete', 'error': err_payload}},
    ]
    snap = _feed_codex_events(tmp_path, events, running=False, process_running=False)
    assert snap['status'] == expected_status
    assert snap['task_status'] == expected_status
    assert snap['process_status'] == 'exited'
    assert snap['task_error_code'] == expected_code
    assert snap['task_error_kind'] == expected_kind
    assert err_payload['message'][:20] in snap['task_error']

    view = LM.build_view(snap, now=now)
    row = AO.session_row(snap, now=now)
    assert view['status'] == row['status'] == expected_status
    assert view['status_group'] == row['status_group'] == 'failed'
    assert view['health_text'] == row['health_text']
    assert view['health_tone'] == row['health_tone'] == 'error'


def test_codex_cancelled_and_new_turn_resets_prior_failure(tmp_path: Path):
    now = time.time()
    events = [
        {'timestamp': now - 10, 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'turn 1'}},
        {'timestamp': now - 8, 'type': 'event_msg', 'payload': {'type': 'task_complete', 'error': {'message': 'HTTP 429 rate limit'}}},
        {'timestamp': now - 4, 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'turn 2'}},
        {'timestamp': now - 1, 'type': 'event_msg', 'payload': {'type': 'task_complete', 'last_agent_message': 'all good'}},
    ]
    snap = _feed_codex_events(tmp_path, events, running=False, process_running=False)
    assert snap['status'] == 'completed'
    assert snap['task_status'] == 'completed'
    assert snap['process_status'] == 'exited'
    assert snap['task_error'] == ''

    view = LM.build_view(snap, now=now)
    row = AO.session_row(snap, now=now)
    assert view['status'] == row['status'] == 'completed'
    assert view['status_group'] == row['status_group'] == 'completed'


# ---------------------------------------------------------------------------
# 5. Probe Invalid Responses & Step Accounting (Fix 5)
# ---------------------------------------------------------------------------
def _start_mock_server(handler_cls):
    server = HTTPServer(('127.0.0.1', 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, _join_url('http', f'127.0.0.1:{port}', '/v1')


@pytest.mark.parametrize(
    'body,content_type,expected_exc',
    [
        (b'{"id":"1","model":"m","choices":[]}', 'application/json', PB.ProbeInvalidResponseError),
        (b'{"id":"1","model":"m","choices":[{"message":{"role":"assistant","content":""}}]}', 'application/json', PB.ProbeInvalidResponseError),
        (b'{"id":"1","model":"m","choices":[{"message":{"role":"assistant","content":"   \\n\\t  "}}]}', 'application/json', PB.ProbeInvalidResponseError),
        (b'{"error":{"message":"quota exceeded","type":"rate_limit_error"}}', 'application/json', PB.ProbeProtocolError),
        (b'{not valid json', 'application/json', PB.ProbeProtocolError),
        (b'<html><body><h1>502 Bad Gateway</h1></body></html>', 'text/html; charset=utf-8', PB.ProbeProtocolError),
        (b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n', 'text/event-stream', PB.ProbeProtocolError),
    ],
)
def test_probe_http_call_rejects_invalid_and_protocol_broken_responses(body, content_type, expected_exc):
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            _ = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *args):
            pass

    server, base_url = _start_mock_server(_Handler)
    try:
        with pytest.raises(expected_exc):
            PB._http_call(protocol='openai', endpoint=base_url, api_key='', model='m', prompt='hello', timeout=5.0)
    finally:
        server.shutdown()
        server.server_close()


def test_probe_http_call_accepts_valid_tool_call():
    tool_body = json.dumps({
        'id': 'chatcmpl-tool',
        'model': 'm',
        'choices': [{
            'index': 0,
            'message': {
                'role': 'assistant',
                'content': None,
                'tool_calls': [{'id': 'call_1', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{"q":"x"}'}}],
            },
        }],
    }).encode('utf-8')

    class _ToolHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            _ = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(tool_body)))
            self.end_headers()
            self.wfile.write(tool_body)
        def log_message(self, *args):
            pass

    server, base_url = _start_mock_server(_ToolHandler)
    try:
        res = PB._http_call(
            protocol='openai', endpoint=base_url, api_key='', model='m', prompt='call tool', timeout=5.0,
            tools=[{'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object'}}}],
        )
        assert res['toolCalls'] and res['toolCalls'][0]['name'] == 'lookup'
        assert res['responseModel'] == 'm'
    finally:
        server.shutdown()
        server.server_close()


def test_probe_suite_executed_7_of_7_empty_choices_is_not_verified():
    empty_body = b'{"id":"1","model":"m","choices":[]}'

    class _EmptyHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            _ = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(empty_body)))
            self.end_headers()
            self.wfile.write(empty_body)
        def log_message(self, *args):
            pass

    server, base_url = _start_mock_server(_EmptyHandler)
    try:
        res = PB.run_probe_suite(
            mode='http',
            endpoint=base_url,
            api_key='',
            model='m',
            allow_network=True,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res['totalSteps'] == 7
    assert res['executedSteps'] == 1
    assert res['validResponseSteps'] == 0
    assert res['passedSteps'] == 0
    assert res['failedSteps'] == 1
    assert res['unexecutedSteps'] == 6
    assert res['authenticity'] == 'watch'
    assert res['failureBreakdown'].get('invalid_response', 0) == 1


# ---------------------------------------------------------------------------
# 6. Security Invariants Preserved (Fix 6)
# ---------------------------------------------------------------------------
def test_non_loopback_plain_http_with_api_key_still_blocked():
    assert PB._is_loopback_url(_join_url('http', '127.0.0.1:8080', '/v1')) is True
    assert PB._is_loopback_url(_join_url('http', '198.51.100.10', '/v1')) is False
    with pytest.raises(ValueError):
        PB._validate_http_url('ftp://198.51.100.10/v1')
    with pytest.raises(ValueError):
        PB._validate_http_url(_join_url('https', 'user:pass@127.0.0.1', '/v1'))
