"""Version acceptance: fixed holdouts, synthetic faults and a local API client only."""
from copy import deepcopy
from itertools import combinations
import json
import threading

import pytest
import model_identifier as MI
import six_checks as S
import version_verifier as V
import verify_report

A = 'deepseek-v4.1-flash-1214'
B = 'deepseek-v4.1-flash-1017'


@pytest.fixture(scope='module')
def owner(tmp_path_factory):
    d = tmp_path_factory.mktemp('fp-version')
    return MI.ModelIdentifier(custom_bank_path=d/'local.json', runs_store_path=d/'runs.json')


def run(owner, scenario='ds1214_match', model=A, **kwargs):
    p = dict(engine='dubias', versionCheck=True, simScenario=scenario, model=model,
             apiKey='private-canary-never-in-exports', **kwargs)
    r = owner.run_identification(p, record=False)
    assert 'private-canary-never-in-exports' not in r['evidenceJSON']
    assert all(x not in r['evidenceJSON'] for x in ('"scores"', '"text"', '"prompt"', '"apiKey"', 'http://'))
    assert verify_report.verify(dict(record=r['evidenceJSON'], sha256=r['evidenceDigest']))['verdict']==r['verdict']
    return r


@pytest.mark.parametrize('scenario,model,top,verdict', [
    ('ds1214_match', A, A, 'MATCHED_CLAIMED'),
    ('ds1214_match', B, A, 'SUSPECTED_SWAP'),
    ('ds1214_stale_1017', A, B, 'SUSPECTED_SWAP'),
    ('ds1214_stale_1017', B, B, 'MATCHED_CLAIMED'),
    ('ds1214_match', 'deepseek-flash', A, 'IDENTIFIED_BLIND'),
    ('ds1214_match', 'unlisted-model', A, 'IDENTIFIED_BLIND'),
    ('gpt63_match', 'gpt-6.3-astra', 'gpt-6.3-astra', 'MATCHED_CLAIMED'),
    ('gemini4_neon_match','gemini-4-neon','gemini-4-neon','MATCHED_CLAIMED'),
])
def test_version_acceptance(owner,scenario,model,top,verdict):
    r=run(owner,scenario,model)
    v=r['versionReview']
    assert r['verdict']==verdict and v['pair'][0]==top and v['status']=='supported'
    assert r['audit']['requests']==r['samplesValid']==6
    assert r['audit']['batchTops']==[top,top]
    assert v['tau']==owner.dubias._ensure_loaded()['calibration']['transition_tau']
    assert v['calibratedOpenSet'] is False
    if verdict=='IDENTIFIED_BLIND':
        assert not r['canSnapshot']
    if top in (A,B):
        assert set(v['pair'])=={A,B}


def test_repeat_disagreement_and_no_recycling(owner):
    s=run(owner,'ds1214_split',versionBudget=60)
    assert s['audit']['requests']==6 and s['audit']['batchTops']==[A,B]
    assert s['verdict']=='SUSPECTED_ROUTING' and not s['canSnapshot']
    m=run(owner,'ds1214_mixed')
    assert m['verdict']=='WATCH_DRIFT' and not m['canSnapshot']


def test_anonymous_bank_preserves_blind_selection(owner,monkeypatch):
    # Replace every model ID (including calibration labels) in memory only.
    # No version suffix, vendor, or alias is available to the scoring policy.
    art=owner.dubias._ensure_loaded()
    ids=art['model_ids']
    names={m:'ref-'+format(i,'x') for i,m in enumerate(ids)}
    hidden=list(names.values())
    head=art['calibration']
    cal=dict(head,binding=dict(head['binding'],model_ids=hidden))
    masked=dict(art,model_ids=hidden,calibration=cal)
    monkeypatch.setattr(owner.dubias,'_ensure_loaded',lambda:masked)
    verifier=V.Verifier(owner.dubias)
    for mid in owner._dubias_demo_samples:
        batches=[verifier.score(S.sample_set(owner,'',mid,again)) for again in (False,True)]
        review=verifier.compare(batches)
        rows=[row for b in batches for row in b.analysis['diagnostics']]
        assert V.decide(review,V.quality_of(rows))[0]=='supported'
        assert review['pair'][0]==names[mid]
    masked['calibration']=head
    with pytest.raises(ValueError,match='温度校准'):
        V.Verifier(owner.dubias)


@pytest.mark.parametrize('fault',['missing','repeated','bad_shape','range'])
def test_quality_overrides_closed_set_and_no_snapshot(owner,monkeypatch,fault):
    original=S.sample_set
    def broken(o,sc,m,again=False):
        samples=deepcopy(original(o,'',A if again else B,again))
        if again:
            samples[-1]['text']={'missing':'', 'repeated':original(o,'',B)[0]['text'],
                'bad_shape':' '.join(map(str,range(1,301))), 'range':'999 '+samples[-1]['text']}[fault]
        return samples
    monkeypatch.setattr(S,'sample_set',broken)
    r=run(owner)
    assert r['verdict']=='WATCH_DRIFT' and not r['canSnapshot']
    assert r['versionReview']['status']=='insufficient'
    if fault=='missing':
        six=owner.run_identification(dict(engine='dubias',model=A,sixChecks=True),record=False)
        assert six['samplesValid']==5 and six['audit']['batchConflict']
        assert six['verdict']=='WATCH_DRIFT' and not six['canSnapshot']


def test_synthetic_gates_and_rehashed_forgery(owner):
    r=run(owner)
    clean=r['versionReview']
    v=deepcopy(clean)
    v['batches'][0]['distances']=[2,2]
    assert V.decide(v,'')[0]=='outside'
    v=deepcopy(clean)
    v['references'][1]['looWins']=0
    assert V.decide(v,'')[0]=='uncertain'
    assert V.decide(clean,'',True)[0]=='uncertain'
    v=deepcopy(clean)
    v['batches'][0]['outsiders']=['other-reference']
    assert V.decide(v,'')[0]=='supported'  # one outsider is not an identity veto
    v=deepcopy(clean)
    v['batches'][0]['margin']=.001
    assert V.decide(v,'')[0]=='uncertain'
    rec=json.loads(r['evidenceJSON'])
    rec['versionReview']['batches'][1]['distances']=[2,2]
    body=json.dumps(rec,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    with pytest.raises(ValueError,match='版本证据'):
        verify_report.verify(dict(record=body,sha256=S.digest(rec)))


def test_knowledge_requires_overlapping_questions_and_cannot_promote():
    refs={m:dict(groups={'math':[['x',x],['y',x],['same',4],[m,100]],
                          'astronomy':[['within tolerance',100+x]]}) for m,x in [('left',1),('right',4)]}
    items=V.contrast(['left','right'],refs.get)
    assert [x[0] for x in items]==['x','y']
    assert not V.contrast(['left','missing'],refs.get)
    assert V.check_knowledge(items,lambda *a,**kw:dict(text='[4,4]'))['opposes']
    assert V.check_knowledge(items,lambda *a,**kw:dict(text='[4,null]'))['status']=='缺测'


def test_transport_stub_early_stop_and_cancel(owner,monkeypatch):
    lock=threading.Lock()
    cases=S.sample_set(owner,'',A)+S.sample_set(owner,'',A,True)
    calls=[]
    monkeypatch.setattr(S.DD,'generate_dubias_challenges',
        lambda **kw: [dict(prompt=str(i), expected_count=x['expected_count'])
                      for i,x in enumerate(cases[len(calls):len(calls)+3],start=len(calls))])
    def stub(**kw):
        assert kw['single_attempt'] and kw['model']==B
        with lock:
            calls.append(kw['prompt'])
        return dict(text=cases[int(kw['prompt'])]['text'],responseModel=B)
    monkeypatch.setattr(S.PB,'_http_call',stub)
    endpoint='http://127.0.0.1:59999/v1/chat/completions'
    r=run(owner,model=B,versionBudget=18,versionKnowledge=True,endpoint=endpoint)
    assert not r['simulated'] and r['verdict']=='SUSPECTED_SWAP'
    assert len(calls)==6 and r['audit']['limit']==19
    assert r['versionReview']['knowledge']['count']==0
    cancel=threading.Event()
    cancel.set()
    with pytest.raises(RuntimeError,match='取消'):
        owner.run_identification(dict(engine='dubias',versionCheck=True,model=A,endpoint=endpoint),cancel_event=cancel)
    assert len(calls)==6


def test_incompatible_options(owner):
    for opt in [dict(versionBudget=5),dict(versionBudget=True),dict(versionKnowledge='false'),dict(versionRefill=1),dict(mode='cli'),
                dict(sixChecks=True),dict(engine='pamela'),dict(includePollution=True)]:
        with pytest.raises(ValueError):
            owner.run_identification(dict({'engine':'dubias','versionCheck':True},**opt))


def test_continuous_audit_does_not_stop_on_initial_match(owner,monkeypatch):
    # Transport and budget test only, not accuracy data. Perturb the final
    # number of each canned answer so none of the scored sequences repeat.
    inputs=S.sample_set(owner,'',A)+S.sample_set(owner,'',A,True)
    replies={}
    def generate(*,count):
        batch=[]
        for _ in range(count):
            i=len(replies)
            item=inputs[i%len(inputs)]
            n=item['expected_count']
            seq=S.DD.requested_numbers(S.DD.parse_numbers(item['text']),n)
            seq[-1]=i+1
            replies[str(i)]=' '.join(map(str,seq))
            batch.append(dict(prompt=str(i),expected_count=n))
        return batch
    monkeypatch.setattr(S.DD,'generate_dubias_challenges',generate)
    monkeypatch.setattr(S.PB,'_http_call',lambda **kw:dict(text=replies[kw['prompt']],responseModel=A))
    r=run(owner,versionBudget=30,endpoint='http://127.0.0.1:59999/v1/chat/completions')
    assert r['sampling']['numericRequests']==r['audit']['requests']==r['samplesValid']==30
    assert r['audit']['batchTops'][:2]==[A,A] and len(r['versionReview']['batches'])==10


def test_blind_pair_stress(owner):
    from evaluate_versions_offline import evaluate
    files=[S.DD.DEMO_SAMPLES_PATH,S.DATA/'dubias_retest_samples.json']
    result=evaluate(V.Verifier(owner.dubias),files,A,B)
    assert all(p['correct'] for p in result['pure'].values())
    assert sum(result['mixed'].values())==62 and result['uniqueReplies']==12
    assert result['mixedByRightCount'][3]['suspected']==20
    assert len(result['missedMixed'])==result['mixed']['no_alert']
    assert all(x['routing']=='no_alert' for x in result['pure'].values())
    with pytest.raises(ValueError,match='repeated'):
        evaluate(V.Verifier(owner.dubias),[files[0]]*2,A,B)


def test_incomplete_audit_never_promotes_first_two_batches(owner,monkeypatch):
    inputs=S.sample_set(owner,'',A)+S.sample_set(owner,'',A,True)
    index=iter(range(9))
    def generate(*,count):
        return [dict(prompt=str(i),expected_count=inputs[i%6]['expected_count'])
                for i in (next(index) for _ in range(count))]
    def stub(**kw):
        i=int(kw['prompt'])
        if i>=6:
            raise TimeoutError
        return dict(text=inputs[i]['text'],responseModel=A)
    monkeypatch.setattr(S.DD,'generate_dubias_challenges',generate)
    monkeypatch.setattr(S.PB,'_http_call',stub)
    r=run(owner,versionBudget=60,endpoint='http://127.0.0.1:59999/v1/chat/completions')
    assert r['audit']['requests']==9 and r['samplesValid']==6
    assert r['versionReview']['status']=='insufficient' and not r['canSnapshot']
    assert r['verdict']=='WATCH_DRIFT' and '审计未完成' in r['summary']


def test_unscorable_initial_batch_has_no_pair(owner,monkeypatch):
    def empty(*args):
        return [dict(text='',expected_count=128) for _ in range(3)]
    monkeypatch.setattr(S,'sample_set',empty)
    r=run(owner,versionBudget=18)
    assert r['audit']['requests']==3 and not r['canSnapshot']
    assert r['versionReview']['pair']==[] and r['versionReview']['status']=='insufficient'


def test_real_backend_offline_version(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from backend_server import BenchBackendState,create_app
    monkeypatch.setenv('AGENT_BENCH_HOME',str(tmp_path))
    state=BenchBackendState(use_live_host=False,auto_weather=False,allow_geo_sync=False,is_capture=True)
    try:
        with TestClient(create_app(state)) as client:
            p=dict(engine='dubias',versionCheck=True,model=A,simScenario='ds1214_stale_1017')
            h={'X-Bench-Fingerprint':'1'}
            assert client.post('/api/fingerprint/identify',json=p).status_code==403
            resp=client.post('/api/fingerprint/identify',json=p,headers=h)
            assert resp.status_code==200
            run=resp.json()['run']
            assert run['profile']=='version' and run['versionReview']['pair']==[B,A]
            assert run['id']==resp.json()['overview']['identification']['runs'][0]['id']
            assert client.post('/api/fingerprint/identify',json=dict(p,versionBudget=999),headers=h).status_code==422
    finally:
        state.stop()


@pytest.mark.parametrize('mid',[A,B])
def test_all_partitions_not_independent_trials(owner,mid):
    # Each six-reply holdout is reused. 20 triplets, 10 complementary partitions.
    v=V.Verifier(owner.dubias)
    cases=S.sample_set(owner,'',mid)+S.sample_set(owner,'',mid,True)
    assert len({x['text'] for x in cases})==6
    cache={c:v.score([cases[i] for i in c]) for c in combinations(range(6),3)}
    assert all(batch.analysis['prediction']==mid for batch in cache.values())
    for c,batch in cache.items():
        if c[0]!=0:
            continue
        other=tuple(i for i in range(6) if i not in c)
        review=v.compare([batch,cache[other]])
        assert review['pair'][0]==mid and V.decide(review,'')[0]=='supported'


def test_two_axes_and_replay_integrity(owner):
    r=run(owner)
    v=deepcopy(r['versionReview'])
    assert v['version']==V.VERSION and v['identity']['model']==A
    assert v['routing']['status']=='no_alert'
    # Preserve convincing main-batch votes while changing corroborated
    # secondary evidence in two different slots.
    for i in (0,1):
        v['batches'][i]['signals'][0]=dict(winner=B,margin=.9,excess=.04)
    d=V.summarize(v,'',False)
    assert d['identity']['model']==A and d['routing']['status']=='suspected'
    v.update(d)
    assert not V.allow_snapshot(v,True)
    v['batches'][1]['signals'][0]['winner']='unrelated'
    assert V.route(v,'')['status']=='no_alert'
    assert V.route(v,'incomplete')['status']=='insufficient'
    assert V.summarize(v,'',True)['identity']['model'] is None
    # Rehashing an edited verdict must not make it verifiable.
    for axis in ('routing','identity'):
        rec=json.loads(r['evidenceJSON'])
        rec['versionReview'][axis]['status']='forged'
        body=json.dumps(rec,ensure_ascii=False,sort_keys=True,separators=(',',':'))
        with pytest.raises(ValueError,match='无法复核'):
            verify_report.verify(dict(record=body,sha256=S.digest(rec)))


@pytest.mark.parametrize('failure',['timeout','truncated'])
def test_bounded_refills_and_attempt_accounting(owner,monkeypatch,failure):
    inputs=S.sample_set(owner,'',A)+S.sample_set(owner,'',A,True)
    issued=iter([0,1,2,0,3,4,5])
    def generate(*,count):
        out=[]
        for _ in range(count):
            i=next(issued)
            out.append(dict(prompt=str(i),expected_count=inputs[i]['expected_count']))
        return out
    calls=[]
    def stub(**kw):
        i=int(kw['prompt'])
        calls.append(i)
        if i==0 and calls.count(0)==1:
            if failure=='timeout':
                raise TimeoutError
            return dict(text=inputs[0]['text'],truncated=True)
        return dict(text=inputs[i]['text'],responseModel=A)
    monkeypatch.setattr(S.DD,'generate_dubias_challenges',generate)
    monkeypatch.setattr(S.PB,'_http_call',stub)
    r=run(owner,endpoint='http://127.0.0.1:59999/v1/chat/completions',versionRefill=True)
    assert r['samplesValid']==6 and r['sampling']['refillUsed']==1
    assert r['sampling']['numericRequests']==len(calls)==7
    assert r['audit']['limit']==9 and r['verdict']=='MATCHED_CLAIMED'
    assert [o['status'] for o in r['audit']['observations']].count(failure)==1


def test_refill_cap_and_rejection_of_unrelated_failures(owner,monkeypatch):
    endpoint='http://127.0.0.1:59999/v1/chat/completions'
    assert [V.refill_limit(dict(versionBudget=n,versionRefill=True)) for n in V.BUDGETS]==[3,5,8,12,12]
    for failure in ['timeout','malformed','auth']:
        calls=[]
        def stub(**kw):
            calls.append(1)
            if failure=='timeout':
                raise TimeoutError
            if failure=='auth':
                raise S.PB.ProbeHttpError('HTTP 401',status_code=401)
            return dict(text='not a numeric sequence')
        monkeypatch.setattr(S.PB,'_http_call',stub)
        if failure=='malformed':
            r=run(owner,versionRefill=True,endpoint=endpoint)
            assert r['versionReview']['routing']['status']=='insufficient'
        else:
            with pytest.raises(ValueError):
                run(owner,versionRefill=True,endpoint=endpoint)
        assert len(calls)==6 if failure=='timeout' else 1<=len(calls)<=3


def test_legacy_v1_projection(owner):
    r=run(owner)
    rec=json.loads(r['evidenceJSON'])
    v=rec['versionReview']
    v.pop('routing')
    v.pop('identity')
    v['version']=V.LEGACY_VERSION
    for b in v['batches']:
        b.pop('signals')
    for key in ('refillLimit','refillUsed'):
        rec['sampling'].pop(key)
    v['status'],v['reason']=V.decide_legacy(v,'')
    body=json.dumps(rec,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    assert verify_report.verify(dict(record=body,sha256=S.digest(rec)))['versionStatus']=='supported'
