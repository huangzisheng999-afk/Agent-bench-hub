"""Audit acceptance: never call a service, import historical answers or use a real store."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

import audit_risk as R
import audit_sessions as S
import audit_timeline as T
import model_identifier as MI
import six_checks as SC
import version_verifier as V
import verify_report


@pytest.mark.parametrize('rate,expected',[(1,[299,473,628]),(2,[149,236,313]),
                                          (3,[99,157,208]),(5,[59,93,124])])
def test_sampling_is_not_detection(rate,expected):
    c = R.coverage(30,300,rate)
    assert c['remaining']==270 and c['conditionalDetection'] is None
    assert [a['need95'] for a in c['captures']]==expected
    for k,n in enumerate(expected,1):
        assert R.capture(n-1,rate/100,k)<.95<=R.capture(n,rate/100,k)


@pytest.mark.parametrize('p',[dict(auditRate=float('nan')),dict(auditRate=True),dict(auditRate=0),
                              dict(auditTarget=0),dict(auditTarget=1.2),dict(auditDeployment='x'*97)])
def test_bad_options(p):
    with pytest.raises(ValueError):
        R.options(p)


def row(i=0, mid='x', n=30, hits=0, alt='y', q=.01):
    ref = dict(usable=True,noise=q,tailNoise=q)
    return dict(at=(datetime(2026,1,1,9,tzinfo=timezone.utc)+timedelta(hours=i*12)).isoformat(),
        state='supported',identity=mid, primary=mid, models=89, votes=2, warnings=[],
        valid=n, planned=n, independent=n, eligible=True, duplicates=0,
        signals=[dict(winner=alt,strong=True,extreme=True) for _ in range(hits)],
        alternatives={alt:dict(strong=hits,extreme=hits,weak=0,support=0,reference=ref)} if hits else {})


def test_persistence_is_not_automatic_confirmation():
    rows = [row(i,hits=1) for i in range(3)]
    d = [T.summarize(rows[:i],90,3)['risk'] for i in [1,2,3]]
    assert [x['level'] for x in d]==['isolated','persistent','watch']
    assert [x['strong'] for x in d]==[1,2,3] and all(not x['alarm'] for x in d)
    assert not R.decide([row(i,hits=1,alt=str(i)) for i in range(10)])['alarm']
    assert R.decide([row(0,hits=3),row(1,hits=3),row(2,hits=3)])['alarm']
    assert not R.decide([row(i,hits=3,q=.15) for i in range(3)])['alarm']
    assert R.decide([row(0,hits=3),row(1,hits=3,alt='z')])['multiple']
    assert R.decide(rows,2)['threshold']>d[-1]['threshold']
    assert R.decide([dict(row(hits=15),eligible=False,state='outside')])['level']=='outside'


def test_time_segmentation_and_switches():
    def sequence(names):
        return T.summarize([row(i,m) for i,m in enumerate(names)],150,3)
    assert sequence('aaaab')['trend']['pattern']=='possible_shift'
    d = sequence('aaaabb')
    assert d['trend']['rebaseline'] and d['risk']['n']==60 and d['risk']['epoch']==2
    assert d['trend']['changes'][0]['beforeN']==120
    assert sequence('aabbaa')['trend']['pattern']=='recovered'
    assert sequence('ababab')['trend']['dayNight']
    assert sequence('ababab')['trend']['timeDependent']
    assert sequence('aaaaaa')['trend']['pattern']=='stable'
    rows = [row(i,hits=i) for i in range(8)]
    assert T.summarize(rows,300,3)['trend']['rising']
    assert not T.summarize([dict(row(i),identity=None,eligible=False) for i in range(4)],30,3)['trend']['changes']


def store_case(path, i, *, payload=None, run=None, request=None, answer=None):
    info = dict(claimedModel='opaque',protocol='openai',referenceDigest='r',scorerDigest='s',
                audit={},sampling={'source':'http'},simulated=False)
    info.update(run or {})
    keys = [{f'q:{i if request is None else request}.{j}', f'a:{i if answer is None else answer}.{j}'} for j in range(30)]
    return S.append(path, dict(dict(apiKey='local-canary',endpoint='private-canary'),**(payload or {})),
                    info,row(i,hits=1),keys,[])


def test_restart_archive_clear_replay_and_privacy(tmp_path):
    path = tmp_path/'ledger.sqlite3'
    first = store_case(path,0)
    sid = first['session']
    assert store_case(path,1,answer=0)['total']==30
    assert store_case(path,2,request=0)['total']==30
    assert store_case(path,3)['risk']['strong']==2
    assert store_case(path,4)['risk']['strong']==3
    assert S.manage(path,'view',sid)['total']==90
    public = S.manage(path,'export',sid)
    assert verify_report.verify(public)['rounds']==5
    assert b'canary' not in path.read_bytes() and 'canary' not in public['record']
    S.manage(path,'archive',sid)
    assert store_case(path,5,answer=0)['total']==0
    assert store_case(path,6)['risk']['epoch']==2
    assert len(S.manage(path,'list')['sessions'])==2
    S.manage(path,'clear',sid)
    with pytest.raises(ValueError):
        S.manage(path,'view',sid)
    with pytest.raises(ValueError):
        S.manage(path,'import',sid)
    with pytest.raises(ValueError):
        store_case(path,7,run={'simulated':True})


@pytest.mark.parametrize('part,name', [('payload',k) for k in ('providerId','endpoint','channel','groupId',
    'groupModelId','auditDeployment','versionRefill','apiKey')]+[('run',k) for k in (
    'protocol','claimedModel','referenceDigest','scorerDigest')])
def test_changed_conditions_never_pool(tmp_path,part,name):
    f = tmp_path/'sessions.db'
    a = store_case(f,0)
    assert store_case(f,1,**{part:{name:'different'}})['session']!=a['session']
    assert store_case(f,2,payload={'auditTarget':300})['total']==60
    assert store_case(f,62)['session']!=a['session']


def test_anonymous_ranking_and_open_set(tmp_path,monkeypatch):
    owner = MI.ModelIdentifier(custom_bank_path=tmp_path/'a',runs_store_path=tmp_path/'b')
    bank = owner.dubias._ensure_loaded()
    hidden = ['ref'+str(j) for j in range(len(bank['model_ids']))]
    cal = bank['calibration']
    masked = dict(bank,model_ids=hidden,calibration=dict(cal,binding=dict(cal['binding'],model_ids=hidden)))
    monkeypatch.setattr(owner.dubias,'_ensure_loaded',lambda:masked)
    v=V.Verifier(owner.dubias)
    refs=R.Reference(v)
    for mid in owner._dubias_demo_samples:
        batches=[v.score(SC.sample_set(owner,'',mid,again)) for again in (False,True)]
        review=v.compare(batches)
        review.update(V.summarize(review,'',False))
        x=refs.extract(review,batches)
        assert x['identity']==hidden[bank['model_ids'].index(mid)]
        assert all(m in hidden for m in x['alternatives'])
        outside=deepcopy(review)
        for b in outside['batches']:
            b['distances']=[10,10]
        outside.update(V.summarize(outside,'',False))
        assert not refs.extract(outside,batches)['eligible']
    a,b=review['pair']
    data=list(refs.model(a))
    data[0],data[1],data[3]=data[0][:3],data[1][:1],data[3][:3]
    refs.models[a]=tuple(data)
    refs.pairs.clear()
    assert not refs.pair(a,b)['usable']


def test_full_path_local_only(tmp_path,monkeypatch):
    owner = MI.ModelIdentifier(custom_bank_path=tmp_path/'a',runs_store_path=tmp_path/'b')
    model = next(iter(owner._dubias_demo_samples))
    args = dict(engine='dubias',versionCheck=True,model=model,auditTarget=60,auditRate=2)
    demo=owner.run_identification(args)
    assert not S.path_for(owner).exists()
    assert demo['versionAudit']['source']=='simulation'
    records = SC.sample_set(owner,'',model)+SC.sample_set(owner,'',model,True)
    cursor = iter(range(6))
    def make(*,count):
        return [dict(prompt=str(i),expected_count=records[i]['expected_count']) for i in [next(cursor) for _ in range(count)]]
    monkeypatch.setattr(SC.DD,'generate_dubias_challenges',make)
    monkeypatch.setattr(SC.PB,'_http_call',lambda **kw:dict(text=records[int(kw['prompt'])]['text'],
        systemFingerprint='secret-marker',replyIdDigest=kw['prompt']))
    result=owner.run_identification(dict(args,endpoint='https://stub.invalid/v1',apiKey='private-canary'),
                                    allow_network=True)
    doc=result['versionAudit']
    assert doc['session'] and doc['source']=='live'
    assert doc['total']==6 and doc['coverage']['remaining']==54
    assert all(x not in result['evidenceJSON'] for x in ('secret-marker','private-canary','stub.invalid'))
    assert verify_report.verify(dict(record=result['evidenceJSON'],sha256=result['evidenceDigest']))
    public=json.loads(result['evidenceJSON'])
    public['versionAudit']['risk']['alarm']=True
    with pytest.raises(ValueError):
        verify_report.verify(dict(record=S.canonical(public),sha256=SC.digest(public)))


@pytest.mark.parametrize('code',[401,403,429,503])
def test_no_refill_after_service_fault(tmp_path,monkeypatch,code):
    owner=MI.ModelIdentifier(custom_bank_path=tmp_path/'a',runs_store_path=tmp_path/'b')
    count=[]
    def stub(**kw):
        count.append(True)
        raise SC.PB.ProbeHttpError('channel error',status_code=code)
    monkeypatch.setattr(SC.PB,'_http_call',stub)
    with pytest.raises(ValueError):
        owner.run_identification(dict(engine='dubias',model='anonymous',versionCheck=True,versionBudget=30,
            endpoint='http://127.0.0.1:5000/v1',versionRefill=True))
    assert 1<=len(count)<=3


def test_local_session_api(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from backend_server import BenchBackendState,create_app
    monkeypatch.setenv('AGENT_BENCH_HOME',str(tmp_path))
    state=BenchBackendState(use_live_host=False,auto_weather=False,allow_geo_sync=False,is_capture=True)
    try:
        with TestClient(create_app(state)) as client:
            url='/api/fingerprint/version-audit'
            assert client.post(url,json={'action':'list'}).status_code==403
            headers={'X-Bench-Fingerprint':'1'}
            assert client.post(url,json={'action':'import'},headers=headers).status_code==422
            doc=store_case(S.path_for(state.model_identifier),0)
            for op in ('list','view','export','archive','clear'):
                res=client.post(url,json={'action':op,'session':doc['session']},headers=headers)
                assert res.status_code==200 and res.headers['Cache-Control']=='no-store'
    finally:
        state.stop()
