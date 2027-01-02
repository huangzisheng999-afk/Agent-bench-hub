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
            assert status['planId']==p['planId'] and status['model']==MODEL and status['source']=='loopback'
            assert status['intent']=='new' and status['parentId']=='' and status['runId'].startswith('audit-')
            assert status['cancelling'] is False
            acc=status['accounting']
            assert acc['limit']==status['total'] and acc['dispatched']==1 and acc['inFlight']==1
            assert acc['succeeded']==0 and acc['notDispatched']==acc['limit']-1
            assert acc['costStatus']=='unknown_price' and acc['estimatedCost'] is None
            post(c,'run',issue(c),status=422)
            assert c.post('/api/fingerprint/cancel',headers=HEAD,json={}).json()['identInflight']
            assert post(c,'progress')['progress']['cancelling'] is True
        finally:
            go.set()
        run_res=future.result(timeout=15)
        doc=run_res['report']
        rcpt=run_res['receipt']
        assert rcpt['dispatched']==1 and rcpt['inFlight']==0 and rcpt['stop']=='cancelled'
        assert rcpt['costStatus']=='unknown_price' and rcpt['estimatedCost'] is None
        assert rcpt['cliProviderRequestsUnknown'] is False
    assert doc['result']['status']=='cancelled' and len(calls)==doc['evidence']['ledger']['attempts']==1
    prog_after=post(c,'progress')['progress']
    assert not state._ident_inflight and prog_after['active'] is False
    lc=prog_after['lastCompleted']
    assert lc['planId']==p['planId'] and lc['reportId']==doc['evidence']['id'] and lc['rootId']==doc['evidence']['id']
    assert lc['status']=='cancelled' and lc['stop']=='cancelled' and lc['recoverableFromHistory'] is True
    assert lc['accounting']['dispatched']==1 and lc['accounting']['inFlight']==0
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


def test_b03_plan_meta_cost_meta_five_states_catalog_counter_and_plan_diff(backend,monkeypatch):
    from datetime import datetime
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    c,state=backend

    # 1) local_free (simulation demo & desktop)
    p_demo=post(c,'plan',DEMO)
    assert p_demo['planMeta']['ttlSeconds']==900 and p_demo['planMeta']['singleUse'] is True
    assert datetime.fromisoformat(p_demo['planMeta']['expiresAt'])>datetime.fromisoformat(p_demo['planMeta']['issuedAt'])
    assert p_demo['costMeta']['status']=='local_free' and p_demo['costMeta']['priceKnown'] is True
    assert p_demo['planDiff']=={'changed':False,'previousPlanId':None,'reasons':[]}
    assert p_demo['catalogCounter']['catalogInferenceRequests']==0

    # eventId and previousPlanId MUST NOT enter plan or alter planId
    p_same=post(c,'plan',dict(DEMO,previousPlanId=p_demo['plan']['planId'],eventId='evt-'+'a'*24))
    assert p_same['plan']['planId']==p_demo['plan']['planId']
    assert 'eventId' not in p_same['plan'] and 'previousPlanId' not in p_same['plan']
    assert p_same['planDiff']=={'changed':False,'previousPlanId':p_demo['plan']['planId'],'reasons':[]}

    p_desk=post(c,'plan',dict(mode='desktop',client='other',model='gpt-6.3-astra',preset='quick',identity=False,media=True,selectedProbes=['image']))
    assert p_desk['costMeta']['status']=='local_free'

    # 2) unknown_price (loopback HTTP without price) -> NEVER local_free
    p_unk=post(c,'plan',dict(model=MODEL,endpoint=LOCAL,preset='quick',identity=False,reasoning=True))
    assert p_unk['costMeta']['status']=='unknown_price' and p_unk['costMeta']['priceKnown'] is False
    assert p_unk['costMeta']['estimatedCost'] is None

    # 3) estimated (loopback HTTP with input/output prices and no media)
    p_est=post(c,'plan',dict(model=MODEL,endpoint=LOCAL,preset='quick',identity=False,reasoning=True,inputPrice=2.0,outputPrice=8.0))
    assert p_est['costMeta']['status']=='estimated' and p_est['costMeta']['priceKnown'] is True
    assert p_est['costMeta']['estimatedCost'] is not None and p_est['costMeta']['estimatedCost']>0

    # 4) unmetered_modality (loopback HTTP with media enabled even if prices supplied)
    p_media=post(c,'plan',dict(model='gpt-6.3-astra',endpoint=LOCAL,preset='quick',identity=False,media=True,selectedProbes=['image'],inputPrice=2.0,outputPrice=8.0))
    assert p_media['costMeta']['status']=='unmetered_modality' and p_media['costMeta']['priceKnown'] is False
    assert p_media['costMeta']['estimatedCost'] is None

    # 5) host_unobservable (CLI mode) -> NEVER local_free
    p_cli=post(c,'plan',dict(mode='cli',cliAgent='codex',model=MODEL,preset='quick'))
    assert p_cli['costMeta']['status']=='host_unobservable' and p_cli['costMeta']['priceKnown'] is False
    assert p_cli['costMeta']['estimatedCost'] is None

    # 6) planDiff reports structured reasons when budget/model/protocol changes
    p_diff=post(c,'plan',dict(model=ALT,endpoint=LOCAL,protocol='responses',preset='quick',identity=False,reasoning=True,maxRequests=2,previousPlanId=p_unk['plan']['planId']))
    assert p_diff['planDiff']['changed'] is True
    assert p_diff['planDiff']['previousPlanId']==p_unk['plan']['planId']
    codes={r['code'] for r in p_diff['planDiff']['reasons']}
    assert {'model_changed','protocol_changed','budget_changed'}<=codes

    # 7) catalogCounter increments on successful /api/fingerprint/models while inference stays 0
    before_cat=p_diff['catalogCounter']['sessionCatalogRequests']
    class ModelsStub(BaseHTTPRequestHandler):
        def log_message(self,*a): pass
        def do_GET(self):
            body=json.dumps({'data':[{'id':MODEL,'context_length':128000}]}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    with ThreadingHTTPServer(('127.0.0.1',0),ModelsStub) as srv:
        th=threading.Thread(target=srv.serve_forever,daemon=True)
        th.start()
        try:
            ep=f'http://127.0.0.1:{srv.server_port}/v1'
            r=c.post('/api/fingerprint/models',headers=HEAD,json={'protocol':'openai','endpoint':ep,'apiKey':''})
            assert r.status_code==200 and r.json()['inference']==0
            after_plan=post(c,'plan',dict(model=MODEL,endpoint=ep,preset='quick',identity=False,reasoning=True))
            assert after_plan['catalogCounter']['sessionCatalogRequests']==before_cat+1
            assert after_plan['catalogCounter']['catalogInferenceRequests']==0
            assert after_plan['catalogCounter']['lastCatalogFetchedAt'] is not None
        finally:
            srv.shutdown()
            th.join(3)


def test_b03_word_compare_and_word_enroll_aliases_preserve_sha256_boundary(backend,report):
    c,_=backend
    rid=report['evidence']['id']
    # Must NOT fail with '不支持的审计操作'; must enforce sha256 check
    bad_cmp=post(c,'word-compare',{'id':rid,'sha256':'wrong-digest'},status=422)
    assert '不支持的审计操作' not in bad_cmp['detail'] and '摘要' in bad_cmp['detail']
    bad_enr=post(c,'word-enroll',{'id':rid,'sha256':'wrong-digest','confirm':True},status=422)
    assert '不支持的审计操作' not in bad_enr['detail'] and '摘要' in bad_enr['detail']
    no_confirm=post(c,'word-enroll',{'id':rid,'sha256':report['sha256']},status=422)
    assert '不支持的审计操作' not in no_confirm['detail'] and '确认' in no_confirm['detail']
