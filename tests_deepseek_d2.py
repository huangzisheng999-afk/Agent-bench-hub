"""D2 workbench regression tests: isolated profiles and synthetic loopback replies only."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest

import deepseek_d2 as D
import fingerprint_orchestrator as O
import fingerprint_verify as V
import fingerprint_evidence as E
import fingerprint_history as H
from tests_service_foundations import owner, MODEL, ALT, LOCAL


def execute(owner, **params):
    cfg = dict(model=MODEL,engine='d2') | params
    p = O.plan(owner,cfg).public
    doc = O.run(owner,dict(cfg,planId=p['planId'],accept=True))
    assert V.verify(doc)['L2']
    assert not doc['result']['canSaveTrustedBaseline']
    assert not doc['result']['routing']['v3Alarm']
    assert not doc['evidence']['errors']
    return doc


@pytest.mark.parametrize('engine,limit', [('d2',8),('d2date',100),('d2cross',100),('d2grid',3)])
def test_opt_in_and_exclusive(owner,engine,limit):
    assert 'd2' not in O.plan(owner,dict(model=MODEL)).public['parts']
    p = dict(model=MODEL,engine=engine,preset='deep')
    plan = O.plan(owner,p).public
    assert limit==plan['parts']['d2']==sum(plan['parts'].values())
    with pytest.raises(ValueError):
        O.plan(owner,dict(p,maxRequests=limit-1))
    doc=execute(owner,**p)
    assert doc['result']['d2']['state']=='demo'
    assert doc['evidence']['ledger']['attempts']==0


@pytest.mark.parametrize('invalid', [dict(mode='cli'),dict(mode='desktop'),dict(protocol='responses'),
                                      dict(engine='d2date',model=ALT),dict(engine='d2cross',model='deepseek-flash')])
def test_wrong_scope(owner,invalid):
    with pytest.raises(ValueError):
        O.plan(owner,dict(model=MODEL,engine='d2') | invalid)


def test_budget_and_protection(owner):
    p=dict(endpoint=LOCAL,model=MODEL,engine='d2')
    plan=O.plan(owner,p).public
    with pytest.raises(ValueError):
        O.run(owner,dict(p,planId=plan['planId']))
    with pytest.raises(ValueError):
        O.run(owner,dict(p,engine='d2date',planId=plan['planId'],accept=True))
    doc=execute(owner,**p,maxOutputTokens=1)
    assert doc['evidence']['ledger']['stop']=='budget'
    assert not doc['evidence']['ledger']['entries']
    assert doc['result']['d2']['family'] is None


def test_protocol_and_malformed_data():
    assert D.likelihoods({}) is None
    b={}
    D.transport(b,'long','dashscope.aliyuncs.com')
    assert b==dict(enable_thinking=False,top_logprobs=5,logprobs=True)
    assert D.vote('long',[-.34,.1]) is None
    assert D.vote('long',[1.,2.01]) is None
    assert D.vote('tag',[.9,.25,True]) is None
    assert D.grid_features('11 '*100) is None
    for val in ([True,1.],[float('nan'),1.],['bad',2.]):
        with pytest.raises(ValueError):
            D.vote('long',val)


def test_derived_date_reference():
    for i,g in enumerate(D.bank()['gaps']):
        mean=[sum(v)/len(v) for v in zip(*g)]
        assert D.vote('long',D.date_features(D.HEADER+'\nX',mean))==i+1
        assert D.date_features('wrong prefix',mean) is None


@pytest.fixture
def wire():
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['content-length'])))
            seen.append(body)
            text,prob=self.server.generate(body,len(seen))
            response=dict(id='fixture-'+str(1 if self.server.repeat else len(seen)),model=body['model'],
                usage=dict(prompt_tokens=90,completion_tokens=40),choices=[dict(
                finish_reason='stop',message=dict(role='assistant',content=text),logprobs=prob)])
            data=json.dumps(response).encode()
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        server.repeat=False
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            yield 'http://127.0.0.1:%s/v1'%server.server_port,server,seen
        finally:
            server.shutdown()
            worker.join(2)


def likelihood(label):
    g=D.bank()['gaps'][label]
    avg=[sum(v)/len(v) for v in zip(*g)]
    t=[dict(logprob=0.,top_logprobs=[dict(logprob=k) for k in [0.,*avg[i:i+4]]])
        for i in range(0,140,4)]
    return D.HEADER+'\nprivate-echo',dict(content=t+[t[-1]])


def test_workbench_loopback_and_retest(owner,wire):
    endpoint,server,seen=wire
    server.generate=lambda body,n:likelihood(1) if 'logprobs'in body else (
        'qwertyuiopasdfghjklzxcvbnmqwerty\n12 45 78 3 91 27 64 8 53 19 86 40\nprivate-echo',None)
    doc=execute(owner,endpoint=endpoint)
    assert len(seen)==8
    assert all(x['temperature']==0 and 'logprobs'not in x and x['max_tokens']==128 for x in seen[:4])
    assert all(x['top_logprobs']==5 and x['temperature']==1 for x in seen[4:])
    assert doc['result']['d2']['date']=='1214'
    assert not any(k in json.dumps(doc) for k in ('private-echo','qwertyuiop','logprobs','fixture-1'))
    rid=doc['evidence']['id']
    assert H.load(owner,rid)['result']['d2']==doc['result']['d2']
    p=O.plan(owner,dict(model=MODEL,endpoint=endpoint,engine='d2',parentId=rid,intent='repeat'))
    assert p.public['parts']['d2']==8
    tamper=deepcopy(doc)
    tamper['evidence']['ledger']['entries'][0]['item']='tag:3'
    tamper['sha256']=E.digest({k:v for k,v in tamper.items()if k!='sha256'})
    with pytest.raises(ValueError):V.verify(tamper)


def test_duplicate_reply_excluded(owner,wire):
    endpoint,server,seen=wire
    server.repeat=True
    server.generate=lambda body,n:('qwertyuiopasdfghjklzxcvbnmqwerty\n12 45 78 3 91 27 64 8 53 19 86 40\nsafe',None)
    doc=execute(owner,endpoint=endpoint)
    assert doc['result']['d2']['valid']<=1
    assert doc['result']['d2']['date'] is None


def test_no_probability_no_hundred_call_loop(owner,wire):
    endpoint,server,seen=wire
    server.generate=lambda body,n:(D.HEADER+'\nx',None)
    doc=execute(owner,endpoint=endpoint,engine='d2date')
    assert len(seen)==3
    assert doc['result']['d2']['state']=='insufficient'


def test_missing_reference_stops_before_sending(owner,monkeypatch,tmp_path):
    bank=tmp_path/'wrong.json'
    bank.write_text('{}')
    monkeypatch.setattr(D,'BANK',bank)
    with pytest.raises(ValueError):
        O.plan(owner,dict(model=MODEL,engine='d2',endpoint=LOCAL))


class FastCancel(threading.Event):
    """Do not wait the inter-request pacing interval in offline window tests."""
    def wait(self,timeout=None):
        if timeout==.32:
            return self.is_set()
        return super().wait(timeout)


def local_window(owner, endpoint, engine, cancel):
    p = dict(endpoint=endpoint,engine=engine,model=MODEL)
    issued = O.plan(owner,p).public
    assert issued['budget']['maximum']==100
    doc = O.run(owner,dict(p,planId=issued['planId'],accept=True),cancel=cancel)
    assert V.verify(doc)['L2'] and not doc['result']['canSaveTrustedBaseline']
    assert not doc['result']['routing']['v3Alarm']
    return doc


@pytest.mark.parametrize('reverse,expected', [(0,'below'),(1,'below'),(3,'review'),(100,'replacement')])
def test_hundred_independent_slots(owner,wire,reverse,expected):
    endpoint,server,seen=wire
    source=[likelihood(i) for i in (0,1)]
    server.generate=lambda body,n:source[int(n>reverse)]
    doc=local_window(owner,endpoint,'d2date',FastCancel())
    result=doc['result']['d2']
    assert result['valid']==len(seen)==100
    assert result['state']==expected and result['reverse']==reverse
    assert result['firstThree']==(3 if reverse>=3 else None)
    assert all(q['model']==MODEL for q in seen)
    assert len({q['messages'][0]['content'] for q in seen})==100
    assert not doc['result']['routing']['v2Alert']


def test_partial_cannot_trigger_window(owner,wire):
    endpoint,server,seen=wire
    cancel=FastCancel()
    alt=likelihood(0)
    def respond(body,n):
        if n==68:cancel.set()
        return alt
    server.generate=respond
    doc=local_window(owner,endpoint,'d2date',cancel)
    assert len(seen)==68 and doc['evidence']['ledger']['stop']=='cancelled'
    assert doc['result']['d2']['state']=='insufficient'


def test_grid_is_not_dubias_evidence(owner,wire):
    import random
    endpoint,server,seen=wire
    rng=random.Random(98)
    text='\n'.join(' '.join(str(rng.randrange(10,100)) for _ in range(10)) for _ in range(10))
    # A perfectly rectangular but shape-ineligible sample is still rejected.
    assert D.grid_features(text) is None
    rng=random.Random(98)
    text='\n'.join(' '.join(str(rng.randrange(10+55*(i%2),44+55*(i%2))) for i in range(10))
                   for _ in range(10))
    assert D.grid_features(text)
    server.generate=lambda body,n:(text if n!=2 else '11 22',None)
    doc=execute(owner,endpoint=endpoint,engine='d2grid')
    assert len(seen)==3
    assert doc['result']['d2']['valid']==1
    assert doc['result']['d2']['reasons']=={'duplicate':1,'format':1}
    assert not doc['evidence']['numeric']['rows']
    assert not doc['result']['identity']['versionSupported']


def test_d2_grant_binding_and_export(wire,tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from tests_service_api import BS,issue,post
    monkeypatch.setenv('AGENT_BENCH_HOME',str(tmp_path))
    endpoint,server,seen=wire
    server.generate=lambda body,n:('no signature',None)
    state=BS.BenchBackendState(use_live_host=False,is_capture=True,auto_weather=False,allow_geo_sync=False)
    try:
        with TestClient(BS.create_app(state)) as client:
            p=dict(model=MODEL,endpoint=endpoint,engine='d2')
            grant=issue(client,p)
            post(client,'run',dict(grant,engine='d2date'),status=422)
            post(client,'run',grant,status=422)
            post(client,'run',dict(issue(client,p),accept=False),status=422)
            assert not seen
            doc=post(client,'run',issue(client,p))['report']
            assert len(seen)==3
            rid=doc['evidence']['id']
            ref=dict(id=rid,sha256=doc['sha256'])
            assert json.loads(post(client,'export',ref)['json'])==doc
            assert post(client,'verify',dict(id=rid))['L2']
            ctx=doc['result']['context']
            post(client,'snapshot',dict(ref,tier='trusted',objectId=ctx['objectId'],channelId=ctx['channelId'],
                                        group=ctx['group'],model=MODEL),status=422)
    finally:
        state.stop()

