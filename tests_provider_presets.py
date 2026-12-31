"""Tests for user-defined custom providers and removal of proxy/MCP endpoints."""
import pytest
import provider_presets as pp
from fastapi.testclient import TestClient
from backend_server import BenchBackendState, create_app


def _url(scheme, host_path):
    return scheme + '://' + host_path


def test_empty_by_default_no_hardcoded_presets(tmp_path, monkeypatch):
    monkeypatch.setattr(pp, 'STORE_PATH', tmp_path / 'custom_providers.json')
    pp.reset_memory_store()
    assert pp.list_profiles(live=True)['profiles'] == []
    assert pp.list_profiles(live=False)['profiles'] == []
    with pytest.raises(ValueError):
        pp.resolve({'protocol': 'openai'}, live=True)


def test_port_shorthand_and_key_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(pp, 'STORE_PATH', tmp_path / 'custom_providers.json')
    vault = {}
    monkeypatch.setattr(pp, '_vault_write', lambda pid, key: vault.__setitem__(pid, key))
    monkeypatch.setattr(pp, '_vault_read', lambda pid: vault.get(pid, ''))
    monkeypatch.setattr(pp, '_vault_delete', lambda pid: vault.pop(pid, None))

    # Port-only shorthand normalizes to loopback /v1
    res = pp.custom_settings({'action': 'save', 'name': '本地端口', 'endpoint': '8080', 'apiKey': 'sk-1'}, live=True)
    pid = res['profile']['id']
    assert res['profile']['endpoint'] == _url('http', '127.0.0.1:8080/v1')
    assert res['profile']['hasKey'] is True
    assert res['activeId'] == pid

    resolved = pp.resolve({'providerId': pid, 'protocol': 'openai'}, live=True)
    assert resolved['endpoint'] == _url('http', '127.0.0.1:8080/v1')
    assert resolved['apiKey'] == 'sk-1'

    # A different listener requires fresh consent, even with the shorthand.
    with pytest.raises(ValueError, match='密钥'):
        pp.custom_settings({'action': 'save', 'id': pid, 'name': '本地端口', 'endpoint': '9090', 'apiKey': ''}, live=True)
    assert pp.resolve({'providerId': pid}, live=True)['apiKey'] == 'sk-1'
    upd = pp.custom_settings({'action': 'save', 'id': pid, 'name': '本地端口', 'endpoint': '9090', 'apiKey': 'sk-2'}, live=True)
    assert pid not in vault and upd['activeId'] != pid
    pid = upd['activeId']
    assert upd['profile']['endpoint'] == _url('http', '127.0.0.1:9090/v1')
    assert upd['profile']['hasKey'] is True
    assert pp.resolve({'providerId': pid, 'protocol': 'openai'}, live=True)['apiKey'] == 'sk-2'

    # Clearing key removes it from vault
    clr = pp.custom_settings({'action': 'save', 'id': pid, 'name': '本地端口', 'endpoint': '9090', 'apiKey': '', 'clearKey': True}, live=True)
    assert clr['profile']['hasKey'] is False
    assert pp.resolve({'providerId': pid, 'protocol': 'openai'}, live=True)['apiKey'] == ''

    # Deleting profile clears activeId
    deleted = pp.custom_settings({'action': 'delete', 'id': pid}, live=True)
    assert deleted['profiles'] == []
    assert deleted['activeId'] == ''


@pytest.mark.parametrize('bad_url', [
    '',
    '0',
    '99999',
    'file:///local',
    _url('https', 'u:pass@sample.invalid/v1'),
    _url('https', 'sample.invalid/v1?q=token'),
    _url('https', 'sample.invalid/v1#token'),
    _url('http', 'sample.invalid/v1'),
    _url('https', 'sample.invalid:65536/v1'),
    _url('https', 'some host/v1'),
])
def test_bad_address_rejected(bad_url):
    with pytest.raises(ValueError):
        pp.custom_fields({'endpoint': bad_url, 'apiKey': 'dummy'})


def test_api_custom_crud_and_proxy_removed(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path))
    pp.reset_memory_store()
    state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False)
    headers = {'X-Bench-Fingerprint': '1'}
    try:
        with TestClient(create_app(state)) as client:
            overview = client.get('/api/fingerprint').json()
            assert 'localProxy' not in overview
            assert 'mcp' not in overview
            assert overview['customProviders']['profiles'] == []
            assert client.get('/api/fingerprint/proxy').status_code == 404

            r1 = client.post('/api/fingerprint/custom', headers=headers, json={
                'action': 'save', 'name': '服务A', 'endpoint': '8080', 'apiKey': 'k1',
            })
            assert r1.status_code == 200
            p1 = r1.json()['profile']
            assert p1['endpoint'] == _url('http', '127.0.0.1:8080/v1') and p1['hasKey'] is True

            r2 = client.post('/api/fingerprint/custom', headers=headers, json={
                'action': 'save', 'name': '服务B', 'endpoint': '127.0.0.1:8081', 'apiKey': '',
            })
            assert r2.status_code == 200
            p2 = r2.json()['profile']
            assert len(r2.json()['profiles']) == 2 and r2.json()['activeId'] == p2['id']

            sel = client.post('/api/fingerprint/custom', headers=headers, json={'action': 'select', 'id': p1['id']})
            assert sel.status_code == 200 and sel.json()['activeId'] == p1['id']

            rem = client.post('/api/fingerprint/custom', headers=headers, json={'action': 'delete', 'id': p1['id']})
            assert rem.status_code == 200 and rem.json()['activeId'] == p2['id']
            assert len(rem.json()['profiles']) == 1
    finally:
        state.stop()


def test_store_path_follows_agent_bench_home_and_override(tmp_path, monkeypatch):
    monkeypatch.setattr(pp, 'STORE_PATH', pp.DEFAULT_STORE_PATH)
    monkeypatch.delenv('AGENT_BENCH_PROVIDERS_FILE', raising=False)
    home = tmp_path / 'isolated-home'
    monkeypatch.setenv('AGENT_BENCH_HOME', str(home))
    assert pp._store_path() == home.resolve() / 'custom_providers.json'
    pp.custom_settings({'action': 'save', 'name': '隔离服务', 'endpoint': '8080', 'apiKey': ''}, live=True)
    assert (home / 'custom_providers.json').is_file()
    assert pp.list_profiles(live=True)['profiles'][0]['name'] == '隔离服务'

    override = tmp_path / 'custom' / 'providers.json'
    monkeypatch.setenv('AGENT_BENCH_PROVIDERS_FILE', str(override))
    assert pp._store_path() == override.resolve()
    assert pp.list_profiles(live=True)['profiles'] == []
    pp.custom_settings({'action': 'save', 'name': '显式路径', 'endpoint': '8081', 'apiKey': ''}, live=True)
    assert override.is_file()
    assert pp.list_profiles(live=True)['profiles'][0]['name'] == '显式路径'


def test_pytest_blocks_writing_source_tree_store(monkeypatch):
    monkeypatch.setattr(pp, 'STORE_PATH', pp.DEFAULT_STORE_PATH)
    monkeypatch.delenv('AGENT_BENCH_HOME', raising=False)
    monkeypatch.delenv('AGENT_BENCH_PROVIDERS_FILE', raising=False)
    with pytest.raises(RuntimeError, match='custom_providers.json'):
        pp.custom_settings({'action': 'save', 'name': 'oops', 'endpoint': 'https://sample.invalid/v1', 'apiKey': ''}, live=True)
