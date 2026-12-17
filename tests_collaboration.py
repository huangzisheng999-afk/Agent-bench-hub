from __future__ import annotations

from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread

from fastapi.testclient import TestClient

from backend_server import BenchBackendState, create_app
from superagent_bridge import SuperagentBridge, demo_snapshot, project, stage


def test_ticket_stage_matches_source_rules_and_detects_stuck():
    a = {'state': 'running', 'report': {'state': 'failed', 'at': '2026-11-30T01:00:00Z'}}
    assert stage({}, a, False) == ('attention', 'failed')
    newer = {'kind': 'trigger', 'at': '2026-11-30T09:01:00+08:00', 'human': True}
    assert stage({'inputs': [newer]}, a, False) == ('running', 'running')
    assert stage({'inputs': [{**newer, 'context': True}]}, a, False) == ('attention', 'failed')
    assert stage({}, a, True) == ('attention', 'stuck')
    assert stage({'ended': {'outcome': 'stopped'}}, a, True) == ('ended', 'stopped')
    assert stage({'delivery': True}, a, False) == ('attention', 'delivery')
    assert stage({}, {'state': 'pending'}, False) == ('queued', 'queued')
    assert stage({}, {'state': 'running', 'report': {'state': 'waiting'}}, False) == ('idle', 'idle')
    assert stage({}, {'state': 'unexpected'}, False) == ('unknown', 'unknown')


def test_projection_retains_full_totals_but_limits_history_and_does_not_guess_routes():
    rows = [{'id': str(i), 'title': 'title', 'updatedAt': '2026-11-30T02:10:10Z',
             'ended': {'outcome': 'stopped'}} for i in range(305)]
    rows.append({'id': 'open', 'title': 'still scheduled', 'execution': {'directory': 'INTERNAL_PATH'}})
    data = project({'healthy': True}, {'tickets': rows}, {}, [{'id': 'pi', 'attached': True}])
    assert data['total'] == 306
    assert data['counts']['queued'] == 1 and data['counts']['ended'] == 305
    assert len(data['tickets']) == 300
    assert next(t for t in data['tickets'] if t['id'] == 'open')['worker'] == ''
    assert 'INTERNAL_PATH' not in json.dumps(data)
    assert data['workers'][0]['active'] is None


def test_real_http_contract_auth_recovery_and_stale(tmp_path, monkeypatch):
    fake_service = {
        '/health': {'ok': True, 'healthy': True, 'paused': False},
        '/state': {'tickets': [{'id': 'fixture', 'title': '<b>Shown as text</b>',
                                'mandate': {'scope': 'NOT_FOR_BENCH'}, 'channels': [{'source': 'manual'}]}],
                   'workerRoutes': [{'ticketId': 'fixture', 'workerId': 'qoder'}],
                   'outbox': [{'secret': 'NOT_FOR_BENCH'}]},
        '/agents': {'routingMaster': {'type': 'codex', 'busy': True}},
        '/agents/connections': [{'id': 'qoder', 'label': 'Qoder', 'attached': True, 'activeTicketIds': []}],
    }
    seen = []
    class Stub(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.command, self.path))
            authorized = self.headers.get('Authorization') == 'Bearer fixture-credential'
            assert self.path != '/health' or self.headers.get('Authorization') is None
            if self.path == '/state' and authorized and fake_service.get('disconnect'):
                self.close_connection = True
                return
            value = fake_service.get(self.path)
            self.send_response(200 if value is not None and (authorized or self.path == '/health') else 401)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())
        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Stub) as service:
        thread = Thread(target=service.serve_forever, daemon=True)
        thread.start()
        path = tmp_path / 'config.json'
        path.write_text(json.dumps({'server': {'port': service.server_port, 'tokenEnv': 'BENCH_TEST_TOKEN'},
                                    'stateDir': 'unused'}))
        bridge = SuperagentBridge(path)
        try:
            monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:1')
            monkeypatch.setenv('BENCH_TEST_TOKEN', 'fixture-credential')
            good = bridge.snapshot()
            assert good['connection'] == 'connected'
            assert good['data']['tickets'][0]['worker'] == 'Qoder'
            assert good['data']['master']['busy'] is True
            assert 'fixture-credential' not in json.dumps(good)
            assert 'NOT_FOR_BENCH' not in json.dumps(good)
            assert [p for method,p in seen if method == 'GET'] == ['/health','/agents','/agents/connections','/state']
            assert bridge.snapshot() is good and len(seen) == 4
            fake_service['disconnect'] = True
            bridge._last = -1
            partial = bridge.snapshot()
            assert partial['connection'] == 'connected' and partial['data']['ticketError'] == 'offline'
            assert partial['data']['workers'] == good['data']['workers']
            assert partial['data']['total'] is None and partial['data']['counts']['queued'] is None
            assert not partial['data']['tickets']
            fake_service['disconnect'] = False
            bridge._last = -1
            assert bridge.snapshot()['data']['total'] == 1
            monkeypatch.setenv('BENCH_TEST_TOKEN', 'incorrect')
            bridge._last = -1
            denied = bridge.snapshot()
            assert denied['connection'] == 'auth' and denied['data'] is None
            path.write_text('{}')
            bridge._last = -1
            assert bridge.snapshot()['connection'] == 'config'
        finally:
            service.shutdown()
            thread.join()


def test_windows_launcher_dpapi_format(monkeypatch, tmp_path):
    import win32crypt
    from superagent_bridge import _token
    monkeypatch.delenv('BENCH_TEST_DPAPI', raising=False)
    file = tmp_path / 'management-token.dpapi'
    fixture = 'isolated-dpapi-token'
    file.write_text(win32crypt.CryptProtectData(fixture.encode('utf-16-le'), None, None, None, None, 0).hex())
    assert _token('BENCH_TEST_DPAPI', file) == fixture


def test_bench_api_only_from_local_app(monkeypatch):
    state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False, is_capture=True,
                              superagent_config=Path('MUST_NOT_READ'))
    headers = {'X-Bench-Collaboration': '1'}
    assert state.superagent is None
    try:
        with TestClient(create_app(state), base_url='http://127.0.0.1:61234') as client:
            assert client.get('/api/collaboration').status_code == 403
            assert client.get('/api/collaboration', headers={**headers, 'Origin':'http://127.0.0.1:12'}).status_code == 403
            assert client.get('/api/collaboration', headers={**headers, 'Host':'other.site'}).status_code == 403
            assert client.get('/api/collaboration', headers={**headers, 'Sec-Fetch-Site':'same-site'}).status_code == 403
            result = client.get('/api/collaboration', headers=headers)
            assert result.headers['cache-control'] == 'no-store'
            assert result.json() == demo_snapshot()
            assert client.get('/api/collaboration?sample=empty',headers=headers).json()['data']['total'] == 0
            assert client.get('/api/collaboration?sample=offline',headers=headers).json()['data'] is None
            assert client.post('/api/collaboration', headers=headers, json={}).status_code == 405
            assert client.post('/api/collaboration/design', headers=headers, content=b'not a zip').status_code == 422
        snapshot = deepcopy(demo_snapshot())
        snapshot['mode'] = 'live'
        class BridgeStub:
            def snapshot(self):
                return snapshot
        state.superagent = BridgeStub()
        with TestClient(create_app(state), base_url='http://127.0.0.1:61234') as client:
            assert client.get('/api/collaboration?sample=offline',headers=headers).json() == snapshot
    finally:
        state.stop()


def test_scoped_partial_and_recovery(tmp_path, monkeypatch):
    import superagent_bridge as bridge
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'stateDir':'unused','server':{'port':8888,'tokenEnv':'TEMP_FIXTURE'}}))
    monkeypatch.setenv('TEMP_FIXTURE', 'placeholder')
    service = {
        '/health': {'ok':True, 'paused':False, 'healthy':True},
        '/agents': {},
        '/agents/connections': [{'id':'pi','reasoningLevel':'high','contextTokens':128000,'args':['DO_NOT_SEND']}],
        '/state': {'tickets': [{'id':'test-01'}]},
    }
    def get(port, path, token=None):
        response = service[path]
        if isinstance(response, str):
            raise bridge.BridgeError(response)
        return response
    monkeypatch.setattr(bridge, '_get', get)
    reader = bridge.SuperagentBridge(config)
    def refresh():
        reader._last = -1
        return reader.snapshot()
    good = refresh()
    assert good['data']['workers'][0]['effort'] == 'high'
    assert good['data']['workers'][0]['context'] == 128000
    assert 'DO_NOT_SEND' not in json.dumps(good)
    service['/health'] = 'offline'
    stale = refresh()
    assert stale['connection'] == 'offline' and stale['data'] == good['data']
    service['/health'] = {'ok':True,'paused':False,'healthy':True}
    for invalid in ('oversize', {}, 'offline'):
        service['/state'] = invalid
        data = refresh()['data']
        assert data['ticketError'] and data['workers'] == good['data']['workers']
        assert data['tickets'] == [] and data['total'] is None
    service['/state'] = 'auth'
    assert refresh() == {'mode':'live', 'connection':'auth', 'data':None}
    service['/state'] = 'offline'
    assert refresh()['data']['total'] is None
    service['/state'] = {'tickets':[]}
    recovered = refresh()['data']
    assert recovered['total'] == 0 and 'ticketError' not in recovered
