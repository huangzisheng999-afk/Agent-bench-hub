"""Only synthetic fixtures, isolated state and in-memory transports."""
import json
from pathlib import Path
import sys
import threading
import pytest

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT/'app'))
import cache_experiment as cache
import probe_runner as pb
import bench_tasks as tasks
import degradation_detector as health
import model_fingerprint as mf
import local_proxy


@pytest.mark.parametrize('reads,expected', [
    ([0,4096,0,4096], 'observed'), ([512,4608,512,4608], 'observed'),
    ([0,127,0,127], 'ambiguous'), ([0,128,0,128], 'observed'),
    ([0,4000,4000,4000], 'ambiguous'), ([0,4096,0,0], 'partial'),
    ([4096,4096,4096,4096], 'ambiguous'), ([0,0,0,0], 'zero'),
    ([None,4000,0,4000], 'missing'), ([0,6500,0,6500], 'invalid'),
    ([0,False,0,4096], 'missing'), ([0,-1,0,4096], 'missing')])
def test_counter_controls(reads, expected):
    rows = [dict(promptTokens=5100,cacheReadTokens=n) for n in reads]
    assert cache.summarize(rows)['state'] == expected
    rows[2]['responseModel'] = 'other'
    assert cache.summarize(rows)['state'] == 'changed'


@pytest.mark.parametrize('protocol', ['openai', 'anthropic'])
def test_serial_payload_and_accounting(protocol, monkeypatch):
    calls = []
    class Reply:
        headers = {}
        def __enter__(self): return self
        def __exit__(self,*a): pass
        def read(self):
            hot = len(calls) in (2,4,6,8)
            read = 4608 if hot else 0
            usage = (dict(input_tokens=32, cache_read_input_tokens=read, cache_creation_input_tokens=4608-read)
                     if protocol == 'anthropic' else dict(prompt_tokens=4640, prompt_cache_hit_tokens=read))
            return json.dumps(dict(model='test',usage=usage)).encode()
    def fake(req,timeout):
        calls.append(json.loads(req.data))
        return Reply()
    monkeypatch.setattr(pb.urllib.request,'urlopen',fake)
    for i in range(2):
        log = []
        r = pb.run_probe_suite(mode='http', suite='cache', endpoint='http://127.0.0.1:1/v1',
            api_key='dummy-secret', protocol=protocol, model='test', runs=3, seed=123,
            on_progress=lambda n,t,s:log.append((n,t)))
        assert log == [(i,4) for i in range(5)]
        assert r['capabilityScore'] is None and r['overallScore'] is None and r['cacheVerified']
        assert r['cacheExperiment']['totalRead'] == 9216
        assert r['cacheExperiment']['totalInput'] == 4640*4
        assert 'BENCH_CACHE' not in json.dumps(r) and 'dummy-secret' not in json.dumps(r)
    if protocol == 'anthropic':
        assert all(c['system'][0]['cache_control'] == {'type':'ephemeral'} for c in calls)
        prefixes = [c['system'][0]['text'] for c in calls]
    else:
        prefixes = [c['messages'][0]['content'] for c in calls]
    assert prefixes[0] == prefixes[1] == prefixes[3] != prefixes[2]
    assert prefixes[4] != prefixes[0] and len(set(map(len,prefixes))) == 1
    assert len(set(c['messages'][-1]['content'] for c in calls)) == 4


def test_zero_vs_missing_proxy_and_meter():
    assert cache.meter({'prompt_tokens_details':{'cached_tokens':0},'prompt_cache_hit_tokens':100},'openai')[1] == 0
    assert cache.meter({'input_tokens_details':{'cached_tokens':8}},'openai')[1] == 8
    state = {}
    local_proxy._extract_usage({'input_tokens':2000},'anthropic',state)
    assert state.get('cacheReadTokens') is None
    local_proxy._extract_usage({'input_tokens':100,'cache_creation_input_tokens':1900,'cache_read_input_tokens':0},'anthropic',state)
    assert state['cacheReadTokens'] == 0 and state['promptTokens'] == 2000


def test_cache_modes_and_cancellation():
    with pytest.raises(ValueError):
        pb.run_probe_suite(mode='cli',suite='cache')
    stop = threading.Event()
    with pytest.raises(RuntimeError,match='取消'):
        pb.run_probe_suite(mode='http',suite='cache',cancel_event=stop,
                           on_progress=lambda n,t,s:stop.set() if n == 1 else None)
    for scene,expected in [('verified','observed'), ('relay_swap','zero'), ('cache_missing','missing')]:
        r = pb.run_probe_suite(mode='http',suite='cache',simulate_scenario=scene)
        assert r['cacheExperiment']['state'] == expected
        assert len(r['probes']) == 1 and not r['items']
        assert r['cacheVerified'] is (True if scene=='verified' else None)


def test_timeout_no_zero_or_wrong(monkeypatch):
    def expired(**kwargs): raise TimeoutError
    monkeypatch.setattr(pb, '_http_call', expired)
    for suite,n in [('quick',1),('cache',1)]:
        r = pb.run_probe_suite(mode='http',suite=suite,endpoint='http://127.0.0.1:1')
        assert r['timeoutCount'] == n and r['capabilityScore'] is None
        assert r['notStarted'] == (6 if suite == 'quick' else 3)
        if suite == 'cache':
            assert r['cacheExperiment']['state']=='timeout' and r['cacheVerified'] is None
        else:
            assert set(r['items'].values()) == {None}


def test_baseline_key_and_replay(tmp_path):
    engine = mf.PassiveFingerprintEngine(tmp_path/'fp.json')
    a = pb.run_probe_suite(mode='http',suite='quick',seed=123)
    engine.record_probe_run(a)
    snap = engine.set_probe_baseline(a['id'])
    assert snap['seed']==123 and not a['cacheExperiment']
    b = pb.run_probe_suite(mode='http',suite='quick',baseline=snap,simulate_scenario='degraded')
    assert b['baselineDiff']['lost']==2 and b['baselineDiff']['p']==.25
    assert b['baselineDiff']['pairs']==4 and b['seed']==123
    for opts in [dict(mode='cli'), dict(mode='http',endpoint='https://other.invalid/v1'),
                 dict(mode='http',suite='full'), dict(mode='http',seed=987)]:
        assert pb.run_probe_suite(**opts,baseline=snap)['baselineDiff'] is None
    c = pb.run_probe_suite(mode='http',suite='cache')
    engine.record_probe_run(c)
    assert not engine.set_probe_baseline(c['id'])
    assert mf.PassiveFingerprintEngine(tmp_path/'fp.json').get_probe_baseline(a['targetKey']+':quick')==snap
    assert tasks.paired(dict.fromkeys(tasks.NAMES,True),dict.fromkeys(tasks.NAMES,False))['p']==.0625


def test_sparse_jsd_exact_null():
    a = {f'{tag}:a{i}':1 for tag,_ in pb.SINGLE_TOKEN_PROMPTS for i in range(4)}
    b = {f'{tag}:b{i}':1 for tag,_ in pb.SINGLE_TOKEN_PROMPTS for i in range(4)}
    r = pb.distribution_test(a,b)
    assert r['jsd']==1 and r['p']==1 and r['allocations']==70**3
    a = {f'{tag}:a':4 for tag,_ in pb.SINGLE_TOKEN_PROMPTS}
    b = {f'{tag}:b':4 for tag,_ in pb.SINGLE_TOKEN_PROMPTS}
    assert pb.distribution_test(a,b)['p']==pytest.approx((2/70)**3)
    assert pb.distribution_test(a,a)['p']==1
    assert pb.distribution_test(a,{}) is None


def test_health_separation():
    session = dict(turns=6,effort='high',input_tokens=45000,output_tokens=50,
                   model='family-mini',request_model='family',events=[dict(kind='tool_end')])
    prior = dict(tpsMedian=30,tpsStd=2,cacheHitRate=.8,outputPerTurn=500)
    r = health.evaluate_session_degradation(session,baseline=prior)
    assert r['metrics']['cacheHitRate'] is None and r['riskScore']==0
    assert r['signals'][0]['status']=='alert'
    session.update(cached_tokens=0,context_ratio=.95,speed_series=[[i,80] for i in range(10)])
    r = health.evaluate_session_degradation(session,baseline=prior)
    assert r['metrics']['cacheHitRate']==0 and r['riskScore']==0
    assert r['cusum']['direction']=='up' and any(s['value']=='上行漂移' for s in r['signals'])
    session.update(api_errors=2,tool_calls=12,repeat_calls=8)
    assert health.evaluate_session_degradation(session)['riskScore']==40


def test_oracles_and_stable_progress():
    for seed in range(60):
        generated = tasks.generate(seed)
        assert generated == tasks.generate(seed)
        for k in tasks.NAMES:
            expected = generated[k]['expected']
            assert tasks.grade(json.dumps(expected),expected)
            assert not tasks.grade('false',expected)
    assert not tasks.grade('{"a":1,"a":2}',{'a':2})
    assert not tasks.grade('true',1)
    for mode,agent in [('http','codex'),('cli','codex'),('cli','ollama')]:
        for suite in ('quick','full'):
            progress=[]
            opts=dict(mode=mode,cli_agent=agent,suite=suite,runs=2)
            r = pb.run_probe_suite(**opts,on_progress=lambda n,t,s:progress.append((n,t)))
            n=pb.estimate_probe_eta(**opts)['totalSteps']
            assert progress == [(i,n) for i in range(n+1)]
            assert r['capabilityScore']==100
            assert bool(r['cacheExperiment']) == (mode=='http' and suite=='full')


def test_full_fixture_repeat_preserves_scores_across_cache_miss(tmp_path):
    engine = mf.PassiveFingerprintEngine(tmp_path/'full.json')
    first = pb.run_probe_suite(mode='http',suite='full',seed=0,simulate_scenario='verified')
    engine.record_probe_run(first)
    base = engine.set_probe_baseline(first['id'])
    repeat = pb.run_probe_suite(mode='http',suite='full',baseline=base,simulate_scenario='verified')
    assert repeat['distributionTest']['jsd']==0 and repeat['distributionTest']['p']==1
    assert repeat['baselineDiff']['capabilityDelta']==0
    missing = pb.run_probe_suite(mode='http',suite='full',baseline=base,simulate_scenario='cache_missing')
    assert missing['capabilityScore']==first['capabilityScore']==100
    assert missing['cacheExperiment']['state']=='missing' and missing['baselineDiff']['p']==1


def test_no_cross_route_baseline_or_key_disclosure():
    one, two = [pb.probe_target('http','openai','codex','name','https://example.invalid/'+path+'?key=example-secret')[1]
                for path in ('foo/v1','bar/v1')]
    assert one != two and 'example-secret' not in one+two
