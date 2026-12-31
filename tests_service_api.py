"""End-to-end route contracts with isolated Bench state and no outside connections."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

import backend_server as BS
import fingerprint_evidence as E
import fingerprint_verify as V
import probe_runner as PB
from tests_service_foundations import MODEL, ALT, LOCAL

BASE='/api/fingerprint/service/'
HEAD={'X-Bench-Fingerprint':'1'}
DEMO=dict(mode='http',preset='quick',model=MODEL,demo=True)


@pytest.fixture(scope='module')
def backend():
    state=BS.BenchBackendState(use_live_host=False,is_capture=True,auto_weather=False,allow_geo_sync=False)
    try:
        with TestClient(BS.create_app(state)) as c:
            yield c,state
    finally:
        state.stop()


def post(client,action,data=None,*,status=200):
    response=client.post(BASE+action,json=data or {},headers=HEAD)
    assert response.status_code==status,response.text[:200]
    if status==200:
        assert response.headers['cache-control']=='no-store'
    return response.json()


def issue(c,params=DEMO):
    x=post(c,'plan',params)
    return dict(params,planId=x['plan']['planId'],authorization=x['authorization'],accept=True)


@pytest.fixture(scope='module')
def report(backend):
    c,_=backend
    args=issue(c,dict(DEMO,preset='standard',inputPrice=1,outputPrice=4))
    return post(c,'run',args)['report']


def test_workbench_static_bundle_and_shell(backend):
    c,_=backend
    html=c.get('/').text
    files=['fingerprint-workbench.css','model-logos.js','fingerprint-views.js','fingerprint-workbench.js']
    for file in files:
        assert html.count('/static/'+file)==1
        assert c.get('/static/'+file).status_code==200
    assert c.get('/static/agent-bench-icon-detailed.png').status_code==200
    assert html.index('model-logos.js')<html.index('fingerprint-views.js')<html.index('fingerprint-workbench.js')<html.index('src="/static/app.js')
    assert html.count('id="sa-start"')==1 and html.count('id="page-fingerprint"')==1
    # Plan C structural & legacy Moss & Stone reuse contract
    for anchor in (
        'id="sa-view-tabs"', 'id="sa-detect-tab"', 'id="sa-history-tab"',
        'id="sa-passive-tab"', 'id="sa-library-tab"', 'id="sa-target-strip"',
        'id="sa-target-summary"', 'id="sa-track"', 'id="sa-track-d2"',
        'id="sa-adv-trigger"', 'id="sa-adv-drawer"', 'qoder-drawer-content',
        'id="sa-compare"', 'id="sa-library"', 'id="fp-matrix-pill"',
    ):
        assert anchor in html, f'Missing Plan C anchor: {anchor}'
    views_js = c.get('/static/fingerprint-views.js').text
    for hook in ('fp-viz-hero', 'six-item', 'fp-seg-pills', 'paintCoverageRadar', 'fp-drift-card', 'fp-evidence-split', 'compareDocs', 'heroVisual', 'agent-bench-icon-detailed.png', 'BenchModelLogos', 'sa-supplement-bar', 'batchTree', '查看补测记录'):
        assert hook in views_js, f'Missing legacy visual hook in fingerprint-views.js: {hook}'


@pytest.mark.parametrize('headers',[
    {},dict(HEAD,origin='http://127.0.0.1:8081'),dict(HEAD,host='other-local-host'),
    {**HEAD,'sec-fetch-site':'cross-site'}])
def test_same_origin_and_ui_guard(backend,headers):
    c,_=backend
    assert c.post(BASE+'plan',json=DEMO,headers=headers).status_code==403


@pytest.mark.parametrize('operation',['unknown','service','delete','publish'])
def test_unknown_service_action_changes_nothing(backend,operation):
    c,_=backend
    before=post(c,'history')
    post(c,operation,status=422)
    assert post(c,'history')==before


def test_plan_has_no_requests_and_no_sensitive_data(backend,monkeypatch):
    c,_=backend
    def forbidden(*args,**kwargs):
        pytest.fail('planning must not perform an inference')
    monkeypatch.setattr(PB,'_http_call',forbidden)
    data=post(c,'plan',{'model':MODEL,'endpoint':LOCAL,'apiKey':'placeholder-only-private','auditDeployment':'private-node'})
    assert data['plan']['source']=='loopback'
    assert all(v not in E.canonical(data) for v in ('placeholder-only-private','private-node','127.0.0.1'))
    assert data['plan']['budget']['maximum']==sum(data['plan']['parts'].values())


@pytest.mark.parametrize('change',[{'model':ALT},{'maxRequests':1},{'protocol':'responses'},
                                    {'preset':'deep'},{'auditDeployment':'other'}, {'authorization':'not-a-grant'}])
def test_changed_selection_cannot_reuse_plan(backend,change):
    c,_=backend
    args=issue(c)
    post(c,'run',dict(args,**change),status=422)
    if 'authorization' not in change:
        post(c,'run',args,status=422)


def test_one_time_grant_even_on_simulation(backend):
    c,_=backend
    p=issue(c)
    post(c,'run',p)
    post(c,'run',p,status=422)


def test_grant_expiry_fails_closed(backend):
    c,state=backend
    p=issue(c)
    state._service_plans[p['authorization']]=(p['planId'],0)
    post(c,'run',p,status=422)


def test_loopback_requires_explicit_confirmation_before_any_call(backend,monkeypatch):
    c,_=backend
    monkeypatch.setattr(PB,'_http_call',lambda **k:pytest.fail('not authorized'))
    p=issue(c,dict(model=MODEL,endpoint=LOCAL,preset='quick'))
    post(c,'run',dict(p,accept=False),status=422)


def test_loopback_partial_progress_inflight_cancel_no_more_sends(backend,monkeypatch):
    c,state=backend
    entered,go=Event(),Event()
    calls=[]
    def slow(**opts):
        calls.append(opts['model'])
        entered.set()
        assert go.wait(10)
        return dict(text='no-ranking',promptTokens=12,completionTokens=3)
    monkeypatch.setattr(PB,'_http_call',slow)
    p=issue(c,dict(model=MODEL,endpoint=LOCAL,concurrency=1))
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(post,c,'run',p)
        try:
            assert entered.wait(10)
            status=post(c,'progress')['progress']
            assert status['active'] and status['kind']=='service' and status['completed']==0
            post(c,'run',issue(c),status=422)
            assert c.post('/api/fingerprint/cancel',headers=HEAD,json={}).json()['identInflight']
        finally:
            go.set()
        doc=future.result(timeout=15)['report']
    assert doc['result']['status']=='cancelled' and len(calls)==doc['evidence']['ledger']['attempts']==1
    assert not state._ident_inflight and post(c,'progress')['progress']=={'active':False}
    assert V.verify(doc)['L2']


def test_ui_export_is_sealed_json_not_a_browser_reserialization(backend,report):
    c,_=backend
    target=dict(id=report['evidence']['id'],sha256=report['sha256'])
    exported=json.loads(post(c,'export',target)['json'])
    assert E.canonical(exported)==E.canonical(report)
    assert V.verify(exported)['L2']
    assert type(exported['evidence']['plan']['budget']['inputPrice']) is float
    # A JS Number round trip (e.g. 1.0 -> 1) must not be used as evidence.
    exported['evidence']['plan']['budget']['inputPrice']=1
    with pytest.raises(ValueError,match='摘要'):
        V.verify(exported)
    post(c,'export',dict(target,sha256='edited'),status=422)


def test_service_verify_does_not_claim_external_attestation(backend,report):
    c,_=backend
    v=post(c,'verify',{'id':report['evidence']['id']})
    assert v['L1'] and v['L2'] and v['L3'] is v['L4'] is None
    assert v['transmissions']==0 and v['requests']==37 and not v['trusted']


def test_service_snapshot_idempotent_and_bound_to_original(backend,report):
    c,_=backend
    ctx=report['result']['context']
    p={k:ctx[k] for k in ('group','channelId','objectId')}
    p.update(id=report['evidence']['id'],model=ctx['claimedModel'],tier='demo',sha256=report['sha256'])
    post(c,'snapshot',dict(p,tier='trusted'),status=422)
    post(c,'snapshot',dict(p,model=ALT),status=422)
    post(c,'snapshot',p)
    post(c,'snapshot',p)
    assert post(c,'report',{'id':p['id']})['report']==report
    data=post(c,'history',dict(tier='demo'))
    assert next(x for x in data['items'] if x['id']==p['id'])['tiers']==['demo']


def test_unknown_report_no_file_path_disclosure(backend):
    c,_=backend
    p={'id':'private/report-name'}
    assert p['id'] not in E.canonical(post(c,'report',p,status=422))


def test_desktop_session_whole_route(backend):
    c,_=backend
    params=dict(mode='desktop',client='other',model='gpt-6.3-astra',preset='quick',
                identity=False,media=True,selectedProbes=['image'])
    result=post(c,'run',issue(c,params))
    g=result['guide']
    assert 'answerKey' not in g and 'packDir' not in g
    fields=('sessionCode','model','client','packId','objectId','revision')
    base={k:g[k] for k in fields}
    p=dict(base,action='submit',kind='image',text='{"not_attached":true}')
    post(c,'guide',dict(p,packId='another-pack'),status=422)
    updated=post(c,'guide',p)['guide']
    assert updated['grades']['image']=='not_attached'
    post(c,'guide',p,status=422)
    base['revision']=updated['revision']
    packet=post(c,'guide',dict(base,action='report'))['report']
    assert V.verify(packet)['L2'] and packet['result']['ability']['missing']==1
    assert not packet['result']['canSaveTrustedBaseline']
    assert post(c,'guide',dict(base,action='report'))['report']==packet
    post(c,'guide',dict(base,action='destroy'),status=422)
    assert post(c,'guide',dict(base,action='destroy',confirm=True))['destroyed']
    post(c,'guide',dict(base,action='report'),status=422)


def test_installed_offline_disables_all_channels(backend,monkeypatch):
    c,state=backend
    monkeypatch.setattr(state,'installed',True)
    for mode in ('http','cli','desktop'):
        post(c,'plan',dict(DEMO,mode=mode),status=422)
    assert post(c,'history')['total']>=0
