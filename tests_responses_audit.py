"""No live traffic: synthetic Responses objects and isolated transport faults."""
import json
import ssl
import sys
import urllib.error
from pathlib import Path

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent/'app'))
import probe_runner as pb
import cache_experiment as ce
from model_fingerprint import PassiveFingerprintEngine

ENDPOINT = 'http://127.0.0.1:1/v1'


class Reply:
    headers = {}
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self):
        return self
    def __exit__(self,*exc):
        pass
    def read(self):
        return json.dumps(self.payload).encode()


def payload(text='OK', read=0, out=15):
    return dict(model='sample', status='completed', output=[
        dict(type='reasoning',summary=[{'text':'never grade'}]),
        dict(type='message', role='assistant', content=[dict(type='output_text',text=text)])],
        usage=dict(input_tokens=4200, output_tokens=out,
                   input_tokens_details=dict(cached_tokens=read,cache_write_tokens=0),
                   output_tokens_details=dict(reasoning_tokens=9)))


@pytest.mark.parametrize('suffix',['','/','/chat/completions','/responses','/messages'])
def test_normalized_url(suffix):
    assert pb._validate_http_url(ENDPOINT+suffix,protocol='responses')==ENDPOINT+'/responses'
    assert pb._resolve_models_url(ENDPOINT+suffix,protocol='responses')==ENDPOINT+'/models'


def test_payload_url_and_text(monkeypatch):
    sent = []
    def fake(req,timeout):
        assert req.full_url==ENDPOINT+'/responses'
        sent.append(json.loads(req.data))
        return Reply(payload('answer', 4197, 19))
    monkeypatch.setattr(pb.urllib.request,'urlopen',fake)
    r=pb._http_call(protocol='openai',endpoint=ENDPOINT+'/responses',model='sample',
                    prompt='task',system='prefix',max_tokens=512,api_key='',
                    reasoning_effort='high')
    assert sent==[dict(model='sample',input=[dict(role='system',content='prefix'),dict(role='user',content='task')],
                       max_output_tokens=512,store=False,reasoning=dict(effort='high'))]
    assert r['text']=='answer' and r['effortSent'] and r['reportedOutput']==19
    assert r['cacheReadTokens']==4197 and r['cacheWriteTokens']==0
    assert r['reasoningTokens']==9 and r['limitField']=='max_output_tokens'


@pytest.mark.parametrize('reads,state',[
    ([4149,0,0,0],'control_high'),([0,4149,4149,4149],'control_high'),
    ([0,0,0,0],'zero'),([0,0,0,4149],'partial'),([0,4149,0,4149],'observed')])
def test_replayed_shapes(monkeypatch,reads,state):
    seen=[]
    def fake(req,timeout):
        body=json.loads(req.data)
        seen.append(body['input'][0]['content'])
        return Reply(payload(read=reads[len(seen)-1]))
    monkeypatch.setattr(pb.urllib.request,'urlopen',fake)
    r=pb.run_probe_suite(mode='http',suite='cache',protocol='responses',endpoint=ENDPOINT,model='sample')
    assert seen[0]==seen[1]==seen[3] and seen[0][-400:]!=seen[2][-400:]
    assert len(seen[0])==len(seen[2])
    assert r['cacheExperiment']['state']==state and r['budgetAudit']['checked']==4
    assert bool(r['cacheVerified'])==(state=='observed')
    assert seen[0] not in json.dumps(r)


@pytest.mark.parametrize('failure', ['tls','timeout','http'])
def test_do_not_replay_uncertain_post(monkeypatch,failure):
    calls=[]
    def fake(req,timeout):
        calls.append(req.full_url)
        if len(calls)==3:
            if failure=='tls':raise ssl.SSLEOFError()
            if failure=='http':raise urllib.error.HTTPError(req.full_url,504,'timeout',{},None)
            raise TimeoutError
        return Reply(payload(read=4096 if len(calls)==2 else 0))
    monkeypatch.setattr(pb.urllib.request,'urlopen',fake)
    r=pb.run_probe_suite(mode='http',suite='full',protocol='responses',endpoint=ENDPOINT,model='sample')
    cache=r['cacheExperiment']
    assert len(calls)==3 and r['completedSteps']==3 and cache['completed']==2
    assert cache['quality']=='incomplete' and cache['rows'][3]['failure']=='skipped'
    assert cache['rows'][1]['read']==4096 and cache['rows'][2]['read'] is None
    assert r['transportFailures'] and r['capabilityScore'] is None and not r['cacheVerified']


def test_cap_is_explicit_not_reasoning_sum(monkeypatch,tmp_path):
    tasks=pb.BT.generate(22)
    answers={v['prompt']:json.dumps(v['expected']) for v in tasks.values()}
    def fake(req,timeout):
        b=json.loads(req.data)
        prompt=b['input'][-1]['content']
        n=b['max_output_tokens']
        return Reply(payload(answers.get(prompt,'7'),out=n+136 if b.get('reasoning',{}).get('effort')=='high' else n))
    monkeypatch.setattr(pb.urllib.request,'urlopen',fake)
    r=pb.run_probe_suite(mode='http',suite='full',protocol='responses',endpoint=ENDPOINT,model='sample',seed=22)
    x=r['budgetAudit']['over']
    assert len(x)==1 and x[0]['limit']==2048 and x[0]['reported']==2184
    assert r['capabilityScore']==100
    engine=PassiveFingerprintEngine(tmp_path/'test.json')
    engine.record_probe_run(r)
    assert engine.set_probe_baseline(r['id']) is None


def test_label_and_protocol_isolation(tmp_path):
    opts=dict(mode='http',endpoint=ENDPOINT,protocol='responses',simulate_scenario='verified')
    e=PassiveFingerprintEngine(tmp_path/'base.json')
    a=pb.run_probe_suite(**opts,group_label='routeA')
    e.record_probe_run(a)
    b=e.set_probe_baseline(a['id'])
    assert pb.run_probe_suite(**opts,group_label='routeA',baseline=b)['baselineDiff']
    assert pb.run_probe_suite(**opts,group_label='routeB',baseline=b)['baselineDiff'] is None
    assert pb.run_probe_suite(**dict(opts,protocol='openai'),group_label='routeA',baseline=b)['baselineDiff'] is None
    with pytest.raises(ValueError):pb.run_probe_suite(**opts,group_label='sk-not-a-real-key')
    with pytest.raises(ValueError):pb.run_probe_suite(**opts,group_label='mytest',api_key='mytest')


def test_incomplete_not_wrong(monkeypatch):
    def fake(req,timeout):
        result=payload('not an answer')
        result['status']='incomplete'
        result['usage'].pop('output_tokens')
        return Reply(result)
    monkeypatch.setattr(pb.urllib.request,'urlopen',fake)
    r=pb.run_probe_suite(mode='http',suite='quick',protocol='responses',endpoint=ENDPOINT,model='sample')
    assert r['capabilityScore'] is None and r['budgetAudit']['unavailable']==7
    assert not r['budgetAudit']['over']


def test_local_responses_http_round_trip():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    bank=pb.BT.generate(508)
    answers={v['prompt']:json.dumps(v['expected']) for v in bank.values()}
    seen=[]
    class Adapter(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append((self.path,body.get('store')))
            content=body['input'][-1]['content']
            result=payload(answers.get(content,'OK'))
            data=json.dumps(result).encode()
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    with ThreadingHTTPServer(('127.0.0.1',0),Adapter) as server:
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            endpoint=f'http://127.0.0.1:{server.server_port}/v1'
            res=pb.run_probe_suite(mode='http',protocol='responses',endpoint=endpoint,model='sample',
                                   group_label='实验组',suite='quick',seed=508)
            assert seen==[('/v1/responses',False)]*7
            assert not res['simulated'] and res['capabilityScore']==100
            assert res['budgetAudit']['checked']==7 and res['groupLabel']=='实验组'
        finally:
            server.shutdown()
            worker.join(timeout=3)


def test_api_contract_and_group_baselines(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv('AGENT_BENCH_HOME',str(tmp_path))
    from backend_server import BenchBackendState,create_app
    state=BenchBackendState(use_live_host=False,auto_weather=False,allow_geo_sync=False,is_capture=True)
    headers={'X-Bench-Fingerprint':'1'}
    body=dict(mode='http',suite='quick',model='sample',endpoint=ENDPOINT,protocol='responses',
              groupLabel='甲',simulateScenario='verified')
    try:
        with TestClient(create_app(state)) as client:
            def run(**kwargs):
                result=client.post('/api/fingerprint/probe',headers=headers,json=dict(body,**kwargs))
                assert result.status_code==200
                return result.json()['run']
            a=run()
            assert a['groupLabel']=='甲' and a['protocol']=='responses' and a['simulated']
            assert client.post('/api/fingerprint/baseline',headers=headers,json={'runId':a['id']}).status_code==200
            assert run()['baselineDiff']['pairs']==4
            assert run(groupLabel='乙')['baselineDiff'] is None
            case=run(suite='cache',simulateScenario='cache_control')
            assert case['cacheExperiment']['state']=='control_high'
            case=run(suite='cache',simulateScenario='cache_interrupt')
            assert case['cacheExperiment']['completed']==2 and case['transportFailures']
            case=run(suite='full',simulateScenario='budget_over')
            assert case['budgetAudit']['over'][0]['reported']==2184
    finally:
        state.stop()


@pytest.mark.parametrize('bad', ['http','shape','timeout'])
def test_stop_after_cache_keep_previous_metrics(monkeypatch, bad):
    seen=[]
    def fake(req,timeout):
        seen.append(1)
        if len(seen)==6:
            if bad=='http':
                raise urllib.error.HTTPError(req.full_url,503,'busy',{},None)
            if bad=='timeout':
                raise TimeoutError
            return Reply(dict(output=1))
        return Reply(payload(read=4096 if len(seen) in (2,4) else 0))
    monkeypatch.setattr(pb.urllib.request,'urlopen',fake)
    r=pb.run_probe_suite(mode='http',suite='full',protocol='responses',endpoint=ENDPOINT,model='sample')
    assert len(seen)==6
    assert r['cacheExperiment']['state']=='observed' and r['budgetAudit']['checked']==5
    assert r['capabilityScore'] is None and r['notStarted']==r['totalSteps']-6
    assert len(r['transportFailures'])==1 and not r['tokenCounts']


@pytest.mark.parametrize('protocol', ['anthropic','openai','responses'])
def test_bad_token_fields_are_unavailable(monkeypatch,protocol):
    data=payload(out='N/A')
    data['usage'].update(completion_tokens='N/A',thinking_tokens='?',completion_tokens_details=1,
                         output_tokens_details=['?'],input_tokens_details={'cached_tokens':-1})
    monkeypatch.setattr(pb.urllib.request,'urlopen',lambda req,timeout:Reply(data))
    result=pb._http_call(protocol=protocol,endpoint=ENDPOINT,model='test',prompt='test',api_key='')
    assert result['reportedOutput'] is None and result['reasoningTokens'] is None
    assert result['cacheReadTokens'] is None


def test_late_http_response_denied(monkeypatch):
    class Late(Reply):
        def read(self):
            clock[0]+=11
            return super().read()
    clock=[0]
    monkeypatch.setattr(pb.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(pb.urllib.request,'urlopen',lambda req,timeout:Late(payload()))
    with pytest.raises(TimeoutError):
        pb._http_call(protocol='responses',endpoint=ENDPOINT,model='sample',prompt='test',api_key='',deadline=10)
