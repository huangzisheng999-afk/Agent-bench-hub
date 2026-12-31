"""End-to-end regressions for catalog planning and durable user data. Loopback only."""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading

from fastapi.testclient import TestClient
import pytest

import backend_server as BS
import installer_support as IS
import provider_presets
from fingerprint_service import ModelCatalog
from fingerprint_verify import verify


MODEL = 'audit-sample-v1'
BASE = '/api/fingerprint/'
HEADERS = {'X-Bench-Fingerprint': '1'}


@pytest.fixture
def catalogs():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, obj):
            raw = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self.reply({'data': [dict(id=MODEL, **self.server.meta)]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['content-length'])))
            parts = body['messages'][-1]['content']
            self.server.sent.append([x['type'] for x in parts if x['type'] != 'text'])
            self.reply(dict(id='local-'+str(len(self.server.sent)), model=MODEL,
                            choices=[dict(message=dict(role='assistant', content='{}'), finish_reason='stop')]))

    servers = []
    try:
        for modalities in (['text', 'image', 'pdf'], ['text', 'audio']):
            srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            srv.url = f'http://127.0.0.1:{srv.server_port}/v1'
            srv.meta = dict(input_modalities=modalities)
            srv.sent = []
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            servers.append(srv)
        yield servers
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


@pytest.fixture
def bench(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('NO_PROXY', '*')
    s = BS.BenchBackendState(is_capture=True, auto_weather=False, allow_geo_sync=False)
    try:
        with TestClient(BS.create_app(s)) as c:
            yield c, s
    finally:
        s.stop()


def post(c, route, payload, status=200):
    r = c.post(BASE + route, headers=HEADERS, json=payload)
    assert r.status_code == status, r.text[:300]
    return r.json()


def media(srv, **overrides):
    return dict(dict(mode='http', endpoint=srv.url, model=MODEL, preset='quick',
                     identity=False, media=True), **overrides)


def issue(c, params):
    ticket = post(c, 'service/plan', params)
    return dict(params, planId=ticket['plan']['planId'], authorization=ticket['authorization'],
                accept=True), ticket['plan']


def test_recommendation_plan_budget_wire_and_grading_agree(bench, catalogs):
    c, _ = bench
    a, b = catalogs
    handles = [post(c, 'models', media(s))['catalogId'] for s in catalogs]
    for srv, handle, expected, wire in (
        (a, handles[0], ['image','pdf'], [['image_url'],['file']]),
        (b, handles[1], ['audio'], [['input_audio']]),
    ):
        rec = c.get(BASE+'profiles', params=dict(model=MODEL, catalogId=handle)).json()['recommendation']
        request, plan = issue(c, media(srv, _endpointMetadata={'inputModalities':['video']}))
        assert rec['multimodalProbes'] == plan['design']['media'] == expected
        assert plan['budget']['limit'] == plan['parts']['media'] == len(expected)
        assert srv.sent == []
        doc = post(c, 'service/run', request)['report']
        assert srv.sent == wire
        assert [row['id'] for row in doc['evidence']['media']] == expected
        assert all(row['expectedCapability'] == 'native' for row in doc['evidence']['media'])
        assert not doc['evidence']['referenceChanged'] and verify(doc)['L2']
    assert 'endpointMetadata' not in c.get(BASE+'profiles', params=dict(
        model=MODEL, mode='cli',catalogId=handles[1])).json()['recommendation']['profile']


def test_refresh_replaces_metadata_and_invalidates_stale_grant(bench, catalogs):
    c, _ = bench
    a, b = catalogs
    post(c, 'models', media(a))
    post(c, 'models', media(b))
    request, _ = issue(c, media(b))
    b.meta = {}
    post(c, 'models', media(b))
    post(c, 'service/run', request, 422)
    rec = c.get(BASE+'profiles', params={'model':MODEL}).json()['recommendation']
    assert 'endpointMetadata' not in rec['profile']
    assert issue(c, media(a))[1]['design']['media'] == ['image','pdf']
    b.meta = dict(input_modalities=['text'])
    post(c, 'models', media(b))
    post(c, 'service/plan', media(b), 422)
    assert not b.sent


def test_manual_choices_and_legacy_specific_use_bound_target(bench, catalogs):
    c, _ = bench
    _, b = catalogs
    post(c, 'models', media(b))
    assert issue(c, media(b, selectedProbes=['pdf']))[1]['design']['media'] == ['pdf']
    result = post(c, 'specific', media(b, includePollution=False, includeMultimodal=True))
    assert b.sent == [['input_audio']]
    assert result['run']['profile']['confidence'] == 'endpoint_metadata'


def test_disabled_probe_does_not_restore_generic_fallback(bench, catalogs):
    c, _ = bench
    _, b = catalogs
    b.meta = dict(input_modalities=['text','audio','pdf'])
    handle = post(c, 'models', media(b))['catalogId']
    post(c, 'profiles/override', dict(profileId='generic-unknown', disabledProbes=['pdf']))
    rec = c.get(BASE+'profiles', params=dict(model=MODEL, catalogId=handle)).json()['recommendation']
    assert rec['multimodalProbes'] == issue(c, media(b))[1]['design']['media'] == ['audio']
    post(c, 'models', media(b, protocol='anthropic'))
    rec = c.get(BASE+'profiles', params=dict(model=MODEL, protocol='anthropic')).json()['recommendation']
    assert rec['multimodalProbes'] == []
    post(c, 'service/plan', media(b, protocol='anthropic'), 422)
    assert b.sent == []


def test_catalog_discriminates_provider_revision_account_protocol_and_stale_fetch():
    cat = ModelCatalog()
    params = dict(endpoint='http://127.0.0.1:12345/v1', model=MODEL, providerId='alpha',
                  providerRevision='rev1', protocol='openai')
    first = cat.begin(params)
    second = cat.begin(params)
    assert cat.finish(second, {MODEL: {'inputModalities':['audio']}})
    assert not cat.finish(first, {})
    assert cat.get(params)['inputModalities'] == ['audio']
    for changes in [dict(providerId='beta'), dict(providerRevision='rev2'),
                    dict(endpoint=params['endpoint']+'/second'),dict(protocol='responses'),
                    dict(mode='desktop'),dict(demo=True)]:
        assert cat.get(dict(params, **changes)) is None
    direct = dict(endpoint=params['endpoint'], apiKey='test-account', model=MODEL)
    cat.finish(cat.begin(direct), {MODEL:{'inputModalities':['pdf']}})
    assert cat.get(dict(direct, apiKey='other-account')) is None


def test_saved_channel_profile_selection_and_plan(bench, catalogs, monkeypatch, tmp_path):
    c, state = bench
    monkeypatch.setattr(state, 'use_live_host', True)
    monkeypatch.setattr(state, 'is_capture', False)
    monkeypatch.setattr(provider_presets,'STORE_PATH', tmp_path/'channels.json')
    ids = []
    for i, srv in enumerate(catalogs):
        pid = post(c, 'custom', dict(action='save', name='test'+str(i), endpoint=srv.url))['profile']['id']
        ids.append(pid)
        post(c, 'models', dict(providerId=pid))
    for pid, choices in zip(ids, (['image','pdf'], ['audio'])):
        post(c, 'custom',dict(action='select', id=pid))
        rec = c.get(BASE+'profiles', params={'model': MODEL}).json()['recommendation']
        params = dict(providerId=pid, model=MODEL, preset='quick', identity=False, media=True)
        assert rec['multimodalProbes'] == issue(c, params)[1]['design']['media'] == choices


@pytest.mark.parametrize('mode', ['desktop', 'cli'])
def test_host_recommendations_never_inherit_http_only_items(bench, mode):
    c, _ = bench
    rec = c.get(BASE+'profiles', params=dict(model=MODEL, mode=mode)).json()['recommendation']
    p = dict(mode=mode, model=MODEL, client='other', cliAgent='codex',
             preset='quick', identity=False, media=True, context=True)
    plan = issue(c, p)[1]
    assert plan['design']['media'] == rec['multimodalProbes']
    assert plan['design']['contextProbes'] == rec['pollutionProbes'] == ['c5_canary']


@pytest.mark.parametrize('args,real', [
    (['--live'], True), (['--installed'], True), (['--demo'], False),
    (['--installed','--smoke'], False), (['--live','--capture'], False)
])
def test_launcher_never_redirects_a_real_home_to_temp(tmp_path, monkeypatch, args, real):
    import run_demo
    home = tmp_path / 'persistent'
    app = tmp_path / 'install'
    app.mkdir()
    monkeypatch.setenv('AGENT_BENCH_HOME', str(home))
    monkeypatch.delenv('AGENT_BENCH_PROVIDERS_FILE', raising=False)
    monkeypatch.setattr(run_demo, 'DEMO', app)
    monkeypatch.setattr(run_demo, 'HOST_EXE', Path(run_demo.__file__))
    monkeypatch.setattr(sys, 'argv', ['run_demo.py', *args])
    class LaunchChecked(Exception):
        pass
    def inspect(**kwargs):
        assert (kwargs['live_home'] == home) == real
        assert (Path(os.environ['AGENT_BENCH_HOME']) == home) == real
        if real and '--installed' in args:
            assert Path(os.environ['AGENT_BENCH_PROVIDERS_FILE']) == home/'data/custom_providers.json'
        if not real:
            assert not home.exists()
        raise LaunchChecked
    monkeypatch.setattr(BS, 'BenchBackendState', inspect)
    with pytest.raises(LaunchChecked):
        run_demo.main()


@pytest.fixture
def install(tmp_path, monkeypatch):
    root, home = tmp_path / 'install', tmp_path / 'persistent'
    root.mkdir()
    (root/'run_demo.py').touch()
    (root/'install-info.json').write_text(json.dumps(dict(app='Agent Bench', installDir=str(root))))
    monkeypatch.setenv('AGENT_BENCH_HOME', str(home))
    monkeypatch.delenv('AGENT_BENCH_PROVIDERS_FILE', raising=False)
    monkeypatch.setenv('AGENT_BENCH_DESKTOP_DIR', str(tmp_path/'desktop'))
    IS.prepare_user_data(root, home, installed=True)
    return root, home/'data'


def test_open_preview_and_real_ledger_share_one_directory(install, monkeypatch):
    root, data = install
    s = BS.BenchBackendState(installed=True, auto_weather=False, allow_geo_sync=False)
    monkeypatch.setattr(s, 'use_live_host', True)
    monkeypatch.setattr(s, 'install_root', root)
    opened = []
    monkeypatch.setattr(os, 'startfile', opened.append, raising=False)
    try:
        with TestClient(BS.create_app(s)) as c:
            post(c, 'service/history', {})
            assert (data/'service-audit.sqlite3').is_file()
            assert c.post('/api/action/open-data').json()['path'] == str(data)
            preview = c.get('/api/installer/uninstall-info').json()
            assert preview['canUninstall'] and [preview['dataDir']] == opened == [str(data)]
            for payload in ({}, {'removeData':'false'}, {'removeData':True,'dataDir':str(root)}):
                assert c.post('/api/installer/uninstall',json=payload).status_code == 422
    finally:
        s.stop()


def test_copy_legacy_preferences_once_without_overwrite(install):
    root, data = install
    for name in ('appearance.json','custom_providers.json'):
        (root/name).write_text('{"rev":1}')
    IS.prepare_user_data(root, data.parent, installed=True)
    assert (data/'custom_providers.json').read_text() == '{"rev":1}'
    (data/'appearance.json').write_text('{"rev":2}')
    IS.prepare_user_data(root, data.parent, installed=True)
    assert (data/'appearance.json').read_text() == '{"rev":2}'
    assert (root/'appearance.json').read_text() == '{"rev":1}'


@pytest.mark.skipif(sys.platform!='win32', reason='Windows uninstaller')
@pytest.mark.parametrize('clear', [False, True])
def test_uninstall_scope_without_running_uninstaller(install, tmp_path, monkeypatch, clear):
    root, data = install
    other = data/'personal.txt'
    other.write_text('keep me')
    for f in ['bench.sqlite3','service-audit.sqlite3','fingerprint-local-v1/model-profile-overrides.json']:
        (data/f).parent.mkdir(parents=True,exist_ok=True)
        (data/f).touch()
    scripts = []
    monkeypatch.setattr(IS.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setattr(IS.subprocess,'Popen',lambda args, **kw:scripts.append(Path(args[-1])))
    summary = IS.trigger_uninstall(root, data, clear)
    assert summary['removeData'] is clear and len(scripts)==1
    script = scripts[0].read_text('utf-8-sig')
    assert ('service-audit.sqlite3' in script) is clear
    assert ('model-profile-overrides.json' in script) is clear
    assert 'personal.txt' not in script and 'Remove-Item -LiteralPath $dataDir -Recurse' not in script
    assert other.read_text()=='keep me'
    for bad in (root, root/'data', data.parent, tmp_path, tmp_path/'other'/'data'):
        assert not IS.uninstall_info(root,bad)['canUninstall']
        with pytest.raises(ValueError):
            IS.trigger_uninstall(root,bad,True)
    assert len(scripts)==1
