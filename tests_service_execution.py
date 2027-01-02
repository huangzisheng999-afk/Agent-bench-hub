"""Transport, concurrency and real process lifecycle tests. Localhost only, never a model CLI."""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import pytest

import dubias_detector as DD
import fingerprint_budget as B
import fingerprint_cli as CLI
import fingerprint_evidence as E
import fingerprint_history as H
import fingerprint_orchestrator as O
import fingerprint_plan as P
import fingerprint_verify as FV
import probe_runner as PB
import provider_presets as providers
import six_checks as SC
from tests_service_foundations import MODEL,ALT,LOCAL,owner


def run(owner,*,options=None,progress=None,cancel=None,live=False,**config):
    p=dict({'model':MODEL},**(options or {}))
    p.update(config)
    ready=O.plan(owner,p,live=live)
    d=O.run(owner,dict(p,planId=ready.public['planId'],accept=True),live=live,progress=progress,cancel=cancel)
    assert FV.verify(d)['L2']
    return d


@pytest.fixture(scope='module')
def server():
    calls=[]
    class Server(BaseHTTPRequestHandler):
        def log_message(self,*a):
            pass
        def do_POST(self):
            data=json.loads(self.rfile.read(int(self.headers['content-length'])))
            calls.append((self.path,data))
            code,body=self.server.reply
            self.send_response(code)
            self.send_header('Content-Type','application/json')
            if code in (302,307):
                self.send_header('Location','/never-follow')
            encoded=json.dumps(body).encode()
            self.send_header('Content-Length',str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
        do_GET=do_POST
    with ThreadingHTTPServer(('127.0.0.1',0),Server) as httpd:
        th=threading.Thread(target=httpd.serve_forever,daemon=True)
        th.start()
        try:
            yield 'http://127.0.0.1:'+str(httpd.server_port)+'/v1',httpd,calls
        finally:
            httpd.shutdown()
            th.join(3)


def completion(protocol,reason):
    if protocol=='openai':
        return dict(choices=[dict(message=dict(role='assistant',content='OK'),finish_reason=reason)])
    if protocol=='responses':
        return dict(status=reason,output=[dict(type='message',content=[dict(type='output_text',text='OK')])])
    if protocol=='anthropic':
        return dict(stop_reason=reason,content=[dict(type='text',text='OK')])
    return dict(candidates=[dict(finishReason=reason,content=dict(parts=[dict(text='OK')]))])


@pytest.mark.parametrize('protocol,reason,status',[
    ('openai','stop','ok'),('openai','content_filter','refusal'),('openai','length','truncated'),
    ('openai','tool_calls','tool_pending'),('openai','unknown','protocol'),
    ('anthropic','end_turn','ok'),('anthropic','max_tokens','truncated'),
    ('anthropic','model_context_window_exceeded','truncated'),('anthropic','refusal','refusal'),
    ('anthropic','pause_turn','tool_pending'),('anthropic','tool_use','tool_pending'),
    ('responses','completed','ok'),('responses','incomplete','truncated'),('responses','failed','protocol'),
    ('gemini','STOP','ok'),('gemini','MAX_TOKENS','truncated'),('gemini','SAFETY','refusal'),
    ('gemini','RECITATION','refusal'),('gemini','CONTINUATION','tool_pending')])
def test_wire_completion_before_grading(server,protocol,reason,status):
    endpoint,srv,history=server
    srv.reply=200,completion(protocol,reason)
    before=len(history)
    meter=B.Meter(B.options({},3))
    try:
        meter.call(PB._http_call,'wire',protocol=protocol,endpoint=endpoint,api_key='',model=MODEL,prompt='OK')
    except PB.ProbeProtocolError:
        assert status=='protocol'
    assert len(history)-before==1
    assert meter.entries[0]['status']==status and meter.entries[0]['metering']=='unknown'


@pytest.mark.parametrize('code,status',[(401,'authentication'),(403,'authentication'),(404,'protocol'),(415,'protocol'),
                       (422,'protocol'),(429,'rate_limit'),(503,'server_error'),(307,'http'),(302,'http')])
def test_non_success_is_one_actual_attempt(server,code,status):
    endpoint,srv,history=server
    srv.reply=code,{'error':{'message':'unsupported max_completion_tokens temperature'}}
    before=len(history)
    m=B.Meter(B.options({},4))
    with pytest.raises(PB.ProbeHttpError):
        m.call(PB._http_call,'target',protocol='openai',endpoint=endpoint,model=MODEL,api_key='',prompt='OK')
    assert len(history)==before+1 and m.entries[0]['status']==status
    assert m.snapshot()['estimatedCost'] is None


def test_response_reason_refusal_beats_truncation(server):
    endpoint,srv,_=server
    srv.reply=200,dict(completion('responses','incomplete'),incomplete_details=dict(reason='content_filter'))
    r=PB._http_call(protocol='responses',endpoint=endpoint,model=MODEL,api_key='',prompt='OK',single_attempt=True)
    assert B.normalize(r)=='refusal' and not r['truncated']


def test_localhost_all_charges_match_server_and_progress(owner,server):
    endpoint,srv,seen=server
    srv.reply=200,dict(completion('openai','stop'),usage={'prompt_tokens':12,'completion_tokens':2})
    before=len(seen)
    progress=[]
    doc=run(owner,model='gpt-6.3-astra',endpoint=endpoint,concurrency=1,progress=lambda *x:progress.append(x))
    ledger=doc['evidence']['ledger']
    assert ledger['attempts']==len(seen)-before==len(progress)==progress[-1][0]
    assert ledger['attempts']<=doc['evidence']['plan']['budget']['limit']==progress[-1][1]
    assert all(x[1]['model']=='gpt-6.3-astra' for x in seen[before:])
    assert ledger['inputTokens']==12*len(progress) and not doc['result']['canSaveTrustedBaseline']


@pytest.mark.parametrize('key,bad',[('maxRequests',-1),('concurrency',0),('concurrency',7),('maxSeconds',0),
             ('maxInputTokens',False),('maxOutputTokens',.1),('maxCost',float('inf')),('maxCost',1),
             ('inputPrice',float('nan')),('outputPrice',-3)])
def test_bad_limit_fails_before_queueing(key,bad):
    with pytest.raises(ValueError):
        B.options({key:bad},3)


def test_pool_shares_context_and_does_not_overrun():
    m=B.Meter(B.options(dict(concurrency=3,maxRequests=5),30))
    peak=0
    active=0
    lock=threading.Lock()
    def worker(**opts):
        nonlocal peak,active
        with lock:
            active+=1
            peak=max(peak,active)
        time.sleep(.025)
        with lock:
            active-=1
        return dict(text='answer')
    def item(_):
        try:
            B.send(worker,'work')
        except B.Stopped:
            pass
    with B.using(m),B.Pool(max_workers=12) as pool:
        list(pool.map(item,range(40)))
    assert m.snapshot()['attempts']==5 and 1<peak<=3 and m.halt=='budget'
    assert B.ACTIVE.get() is None


def test_cancel_during_inflight_includes_completed_attempts():
    cancel=threading.Event()
    m=B.Meter(B.options(dict(concurrency=1),8),cancel)
    def one(**kw):
        cancel.set()
        return dict(text='arrived')
    assert m.call(one,'one')['text']=='arrived'
    with pytest.raises(B.Stopped):
        m.call(lambda **_:pytest.fail('post-cancel send'),'two')
    assert m.snapshot()['attempts']==1 and m.entries[0]['status']=='ok' and m.halt=='cancelled'


@pytest.mark.parametrize('stop',['cancelled','budget','deadline','authentication'])
def test_reserve_cleanup_even_after_stop(stop):
    m=B.Meter(B.options({},2))
    clean=[]
    m.call(lambda **_:'temp','upload',kind='upload')
    if stop=='cancelled':
        m.cancel.set()
    elif stop=='deadline':
        m.deadline=time.monotonic()-1
    elif stop=='authentication':
        m.halt=stop
    with pytest.raises(B.Stopped):
        m.call(lambda **_:pytest.fail('unreserved send'),'next')
    if stop=='deadline':
        with pytest.raises(TimeoutError):
            m.call(lambda **_:clean.append(1) or True,'remove',kind='cleanup')
        assert not clean and m.snapshot()['failedCleanup']==1 and m.entries[-1]['wireState']=='not_started'
    else:
        assert m.call(lambda **_:clean.append(1) or True,'remove',kind='cleanup')
        assert clean==[1]
    assert m.halt==stop and m.snapshot()['auxiliary']==2 and m.snapshot()['inference']==0


def test_no_upload_without_delete_capacity():
    m=B.Meter(B.options({},1))
    with pytest.raises(B.Stopped):
        m.call(lambda **_:pytest.fail('unfunded cleanup'),'file',kind='upload')
    assert not m.entries


def test_observer_failure_never_charges_twice_or_loses_cleanup():
    def failed(*args):
        raise RuntimeError('view closed')
    m=B.Meter(B.options({},2),progress=failed)
    assert m.call(lambda **_:'handle','file',kind='upload')=='handle'
    m.call(lambda **_:False,'delete',kind='cleanup')
    assert m.snapshot()['failedCleanup']==1 and len(m.entries)==2


def test_retries_charge_the_same_logical_question():
    track=[]
    def invoke(**opts):
        track.append(opts)
        if len(track)==1:
            raise ConnectionError
        return dict(text='ok')
    m=B.Meter(B.options({},2),retries=1)
    assert m.call(invoke,'target')['responseStatus']=='ok'
    assert all(x['single_attempt'] and not x['replay_transient'] for x in track)
    assert (m.snapshot()['logical'],m.snapshot()['attempts'],m.snapshot()['retries'])==(1,2,1)


def test_mixed_missing_and_measured_cost_is_unknown():
    m=B.Meter(B.options(dict(inputPrice=2,outputPrice=4),2))
    m.call(lambda **_:dict(text='OK',promptTokens=12,reportedOutput=8),'a')
    assert m.snapshot()['estimatedCost']==pytest.approx(.000056)
    m.call(lambda **_:dict(text='OK',promptTokens=2),'b')
    assert not m.snapshot()['complete'] and m.snapshot()['estimatedCost'] is None


@pytest.mark.parametrize('opts,params',[
    (dict(maxInputTokens=30),dict(prompt='short')), (dict(maxOutputTokens=3),dict(max_tokens=4)),
    (dict(maxCost=.0001,inputPrice=1,outputPrice=1),dict(prompt='any')),
    (dict(maxInputTokens=5000),dict(content_parts=[{'type':'image'}])),
    (dict(maxOutputTokens=999),dict(cli_agent='test'))])
def test_conservative_preallocation_never_debits_unknown(opts,params):
    m=B.Meter(B.options(opts,2))
    with pytest.raises(B.Stopped):
        m.call(lambda **_:pytest.fail('unfunded charge'),'start',**params)
    assert not m.entries


def test_unmeasured_output_with_ceiling_stops_future_requests():
    m=B.Meter(B.options(dict(maxOutputTokens=256),3))
    m.call(lambda **_:dict(text='OK'),'a')
    assert m.halt=='budget'


@pytest.mark.parametrize('arguments',[['-B'],['-I','-X','utf8']])
def test_cli_runs_in_empty_directory_with_filtered_environment(monkeypatch,arguments):
    monkeypatch.setenv('FINGERPRINT_PRIVATE_TEST','do-not-forward')
    code="import os,sys,json;print(json.dumps([os.getcwd(),os.environ['HOME'],os.getenv('FINGERPRINT_PRIVATE_TEST'),sys.stdin.read()]))"
    r=CLI.run([sys.executable,*arguments,'-c',code],'探针',5,None,dict(FINGERPRINT_PRIVATE_TEST='not forwarded'))
    cwd,home,secret,answer=json.loads(r.stdout)
    assert Path(cwd)!=Path.cwd() and cwd==home and not Path(cwd).exists()
    assert secret is None and answer=='探针' and r.returncode==0


def test_cli_already_cancelled_never_spawns(monkeypatch):
    ev=threading.Event()
    ev.set()
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**kw:pytest.fail('launched'))
    with pytest.raises(B.Stopped):
        CLI.run([sys.executable],None,1,ev,{})


@pytest.mark.parametrize('reason',['cancel','timeout'])
def test_cli_reaps_only_owned_child_tree(tmp_path,reason):
    # A harmless local Python grandchild writes a marker only if the owned tree leaks.
    ready=tmp_path/'ready'
    late=tmp_path/'stale'
    child=f"from pathlib import Path;import time;Path({str(ready)!r}).touch();time.sleep(2.6);Path({str(late)!r}).touch()"
    parent=f"import subprocess,sys,time;subprocess.Popen([sys.executable,'-I','-c',{child!r}]);time.sleep(10)"
    ev=threading.Event()
    def signal():
        end=time.monotonic()+3
        while not ready.exists() and time.monotonic()<end:
            time.sleep(.02)
        ev.set()
    th=threading.Thread(target=signal)
    if reason=='cancel':
        th.start()
    sentinel=subprocess.Popen([sys.executable,'-I','-c','import time;time.sleep(6)'],
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        with pytest.raises(B.Stopped if reason=='cancel' else subprocess.TimeoutExpired):
            CLI.run([sys.executable,'-I','-c',parent],None,5 if reason=='cancel' else 1.5,ev,{})
        if reason=='cancel':
            th.join(3)
        assert ready.exists()
        time.sleep(2.8)
        assert not late.exists() and sentinel.poll() is None
    finally:
        if sentinel.poll() is None:
            sentinel.terminate()
        sentinel.wait(5)


def test_provider_deleted_profile_does_not_switch_silently(monkeypatch):
    monkeypatch.setattr(providers,'_load_store',lambda **_:dict(activeId='other',profiles=[dict(id='other')]))
    with pytest.raises(ValueError):
        providers.resolve(dict(providerId='deleted'),live=True)


def test_budget_propagates_through_real_backend_cancellation(owner,monkeypatch):
    ev=threading.Event()
    calls=[]
    def reply(**kw):
        calls.append(kw['model'])
        ev.set()
        return dict(text='OK')
    monkeypatch.setattr(PB,'_http_call',reply)
    d=run(owner,cancel=ev,endpoint=LOCAL,concurrency=1)
    assert calls==[MODEL] and d['result']['status']=='cancelled' and d['evidence']['ledger']['attempts']==1
    assert H.history(owner)['total']==1


def test_operation_binds_plan_before_outbound(owner,monkeypatch):
    monkeypatch.setattr(PB,'_http_call',lambda **_:pytest.fail('unapproved'))
    p=dict(model=MODEL,endpoint=LOCAL)
    approved=O.plan(owner,p).public['planId']
    with pytest.raises(ValueError,match='预算'):
        O.run(owner,dict(p,planId=approved))
    for k,v in [('model',ALT),('apiKey','fixture'),('maxRequests',1),('protocol','responses'),('rounds',2)]:
        with pytest.raises(ValueError):
            O.run(owner,dict(p,planId=approved,accept=True,**{k:v}))


def test_opt_in_refill_replaces_only_truncation_and_timeout(owner,monkeypatch):
    attempts=[]
    def reply(**kw):
        attempts.append(kw)
        if len(attempts)==1:
            raise TimeoutError
        if len(attempts)==2:
            return dict(text='1 2',truncated=True)
        return dict(text='364 '*330)
    monkeypatch.setattr(PB,'_http_call',reply)
    doc=run(owner,preset='quick',numericBudget=6,endpoint=LOCAL,versionRefill=True,concurrency=1)
    l=doc['evidence']['ledger']
    assert l['refills']==2 and l['attempts']==8
    assert [a['logicalId'] for a in l['entries'] if a['kind']=='refill']==['numbers:1','numbers:2']
    assert len(doc['result']['otherSamples'])==2 and doc['result']['valid']==0


def test_tokenizer_uses_eleven_not_duplicated_again(owner):
    d=run(owner)
    sections=Counter(x['section'] for x in d['evidence']['ledger']['entries'])
    assert sections['numbers']==6 and sections['tokenizer']==11 and sections['knowledge']==0
    assert d['result']['tokenizer']['models']==280 and d['result']['tokenizer']['classes']==62


def test_charge_cap_partial_keeps_earlier_sections(owner):
    d=run(owner,maxRequests=17)
    assert d['result']['valid']==6 and d['result']['tokenizer']['complete']
    assert d['result']['capabilities']['reasoning']['missing']==4
    assert d['evidence']['ledger']['stop']=='budget' and d['evidence']['ledger']['simulated']==17


def test_private_endpoint_body_and_credentials_never_export(owner,monkeypatch):
    secret='no-export-live-value'
    private='reflected-account-string'
    def reply(**kw):
        return dict(text=private,responseModel=secret,systemFingerprint='hidden-deployment',
                    wireFormat=private,replyIdDigest=secret)
    monkeypatch.setattr(PB,'_http_call',reply)
    doc=run(owner,endpoint=LOCAL,apiKey=secret,auditDeployment='private-label')
    data=E.canonical(doc)
    for x in (secret,private,'hidden-deployment',LOCAL,'private-label',str(owner.runs_store_path)):
        assert x not in data
        assert x.encode() not in E.store_path(owner).read_bytes()
    assert doc['evidence']['environment']['responseConflict']


def test_locked_detector_on_bank_replacement(owner,monkeypatch):
    def reply(**opts):
        owner.dubias=DD.DubiasDetector()
        return dict(text='OK')
    monkeypatch.setattr(PB,'_http_call',reply)
    doc=run(owner,endpoint=LOCAL,concurrency=1)
    assert doc['evidence']['referenceChanged'] and not doc['result']['canSaveTrustedBaseline']
    assert doc['evidence']['ledger']['attempts']<=3


@pytest.mark.parametrize('tamper',['finishCause','ledgerCause','status','extraStop','fakeTime'])
def test_stop_accounting_cannot_relabel_terminal_cause(owner,monkeypatch,tamper):
    import fingerprint_report as R
    monkeypatch.setattr(PB,'_http_call',lambda **kw:dict(httpStatus=429,text='retry later'))
    d=run(owner,endpoint=LOCAL,preset='quick',concurrency=1)
    raw=d['evidence']
    ledger=raw['ledger']
    a=ledger['entries'][0]
    assert len(ledger['entries'])==1 and ledger['stop']==a['status']=='rate_limit'
    if tamper=='finishCause':a['stopAfter']='tls'
    if tamper=='ledgerCause':ledger['stop']='authentication'
    if tamper=='status':a['httpStatus']=403
    if tamper=='extraStop':a['stopAfter']=ledger['stop']='server_error'
    if tamper=='fakeTime':a['elapsedMs']=raw['elapsedMs']+60000
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


@pytest.mark.parametrize('status,answer,expect',[(307,'OK','http'),(408,'late','timeout'),(429,'text','rate_limit'),
                                               ('200','text','invalid_response'),(False,'text','invalid_response'),
                                               (502,'bad','server_error'),(400,'bad','protocol')])
def test_failure_never_admitted_by_body(status,answer,expect):
    assert B.normalize(dict(httpStatus=status,text=answer))==expect


def test_response_dictionary_bad_failure_shape_is_never_passed_to_grader():
    m=B.Meter(B.options({},2))
    r=m.call(lambda **kw:dict(text='OK',failure=['error']),'mock')
    assert r['responseStatus']==r['failure']=='invalid_response'
    assert m.snapshot()['entries'][0]['status']=='invalid_response'


def test_unknown_failure_is_normalized_to_bounded_vocabulary():
    m=B.Meter(B.options({},1))
    r=m.call(lambda **kw:dict(text='OK',failure='unrecognized'),'mock')
    assert r['failure']=='transport'


@pytest.mark.parametrize('cfg,expected',[
    ({}, {'numbers','tokenizer','reasoning','tools','media','context'}),
    (dict(media=False), {'numbers','tokenizer','reasoning','tools','context'}),
    (dict(context=False), {'numbers','tokenizer','reasoning','tools','media'}),
    (dict(preset='deep',engine='both',model='gpt-6.3-astra'),
        {'numbers','tokenizer','reasoning','tools','media','context'}),
])
def test_finished_items_are_emitted_without_premature_report_access(owner,cfg,expected):
    p=dict({'model':MODEL},**cfg)
    ready=O.plan(owner,p)
    items=[]
    doc=O.run(owner,dict(p,planId=ready.public['planId'],accept=True),partial=items.append)
    raw=doc['evidence']
    assert raw['errors']==[]
    assert FV.verify(doc)['L2']
    states={item['section']:item for item in items}
    assert expected.issubset(states)
    for section in expected & {'context','media'}:
        assert states[section]['valid']==doc['result']['capabilities'][section]['tested']
    if not cfg:
        assert not doc['result']['incomplete'] and doc['result']['title'].startswith('演示完成')


def test_failed_optional_phase_keeps_completed_core_and_reason(owner,monkeypatch):
    def fail(*a):
        raise KeyError('controlled private test detail')
    monkeypatch.setattr(O.Run,'specific',fail)
    doc=run(owner)
    assert doc['evidence']['errors']==[{'section':'specific','type':'KeyError'}]
    assert doc['result']['valid']==6 and doc['result']['capabilities']['reasoning']['tested']==4
    assert doc['result']['incomplete'] and '专项' in doc['text'] and 'controlled private' not in E.canonical(doc)
    assert not doc['result']['canSaveTrustedBaseline']


@pytest.mark.parametrize('protocol,reason,origin,expected',[
    ('gemini','STOP',dict(responseId='test-response'),E.sha('test-response')),
    ('openai','stop',dict(id={'invalid':'format'}),None),
    ('responses','completed',dict(id=' '),None),
    ('anthropic','end_turn',dict(id='server-id'),E.sha('server-id'))])
def test_reply_identity_is_read_from_actual_wire_only(server,protocol,reason,origin,expected):
    endpoint,srv,_=server
    srv.reply=200,dict(completion(protocol,reason),**origin)
    r=PB._http_call(protocol=protocol,endpoint=endpoint,model=MODEL,api_key='',prompt='OK',single_attempt=True)
    assert r.get('replyIdDigest')==expected


@pytest.fixture(scope='module')
def media_receiver():
    """Only locally generated probes and synthetic replies. No external API or credential."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def respond(self,status,payload):
            body=json.dumps(payload).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-type','application/json')
            self.send_header('Content-length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            srv=self.server
            data=self.rfile.read(int(self.headers['content-length']))
            if self.path.endswith('/files'):
                srv.calls.append('upload')
                if srv.stop=='upload':srv.cancel.set()
                return self.respond(200,dict(id=srv.assigned))
            payload=json.loads(data)
            srv.calls.append('model')
            if srv.fail and srv.calls.count('model')==1:
                return self.respond(400,dict(error=dict(message='unsupported audio syntax')))
            if srv.stop=='model':srv.cancel.set()
            wire=completion('responses','completed') if self.path.endswith('/responses') else completion('openai','stop')
            text='{"pitch_sequence":["high"],"pulse_count":1}'
            if 'output' in wire:
                wire['output'][0]['content'][0]['text']=text
            else:
                wire['choices'][0]['message']['content']=text
            self.respond(200,dict(wire,id='response-'+str(len(srv.calls)),model=payload['model']))
        def do_DELETE(self):
            self.server.calls.append('cleanup')
            self.server.deleted=self.path.split('/')[-1]
            return self.respond(200,self.server.remove)
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            yield 'http://127.0.0.1:'+str(server.server_port)+'/v1',server
        finally:
            server.shutdown()
            thread.join(3)


def file_case(owner,media_receiver,*,stop='',assigned='file-mock-1',response=None,adapt=False,**options):
    addr,srv=media_receiver
    srv.stop=stop
    srv.cancel=threading.Event()
    srv.fail=adapt
    srv.assigned=assigned
    srv.remove=response if response is not None else dict(id=assigned,deleted=True)
    srv.calls=[]
    srv.deleted=None
    config=dict(endpoint=addr,model='gpt-6.3-astra',preset='quick',identity=False,media=True,
                selectedProbes=['audio'],protocol='responses',allowFilesApi=not adapt,allowAdapt=adapt)
    d=run(owner,options=dict(config,**options),cancel=srv.cancel)
    assert 'file-mock-1' not in E.canonical(d)
    return d,srv


@pytest.mark.parametrize('protocol',['openai','responses'])
def test_adaptation_has_the_original_400_logical_id(owner,media_receiver,protocol):
    d,srv=file_case(owner,media_receiver,adapt=True,protocol=protocol)
    ledger=d['evidence']['ledger']
    assert srv.calls==['model','model'] and ledger['logical']==1 and ledger['adaptations']==1
    assert [a['status'] for a in ledger['entries']]==['protocol','ok']
    assert ledger['attempts']==2 and d['result']['capabilities']['media']['failed']==1


@pytest.mark.parametrize('limit',[1,2])
def test_file_probe_that_cannot_finish_is_never_uploaded(owner,media_receiver,limit):
    d,srv=file_case(owner,media_receiver,maxRequests=limit)
    assert not srv.calls and d['evidence']['ledger']['stop']=='budget'
    assert d['result']['capabilities']['media']['missing']==1


@pytest.mark.parametrize('reply,ack',[
    (dict(id='file-mock-1',deleted=True),True),
    (dict(id='file-mock-1',deleted=False),False),
    (dict(id='file-other',deleted=True),False),
    (dict(deleted='yes'),False),({},False)])
def test_file_cleanup_receipt_requires_own_file(owner,media_receiver,reply,ack):
    d,srv=file_case(owner,media_receiver,response=reply)
    l=d['evidence']['ledger']
    assert srv.calls==['upload','model','cleanup'] and srv.deleted==srv.assigned
    assert l['attempts']==3 and l['auxiliary']==2 and l['inference']==1
    assert l['failedCleanup']==int(not ack)
    if not ack:
        assert d['result']['incomplete'] and '清理未确认' in d['text']


@pytest.mark.parametrize('stop',['upload','model'])
def test_cancellation_keeps_exactly_one_cleanup(owner,media_receiver,stop):
    d,srv=file_case(owner,media_receiver,stop=stop)
    assert srv.calls==(['upload','cleanup'] if stop=='upload' else ['upload','model','cleanup'])
    assert srv.deleted==srv.assigned and d['evidence']['ledger']['stop']=='cancelled'
    assert d['evidence']['ledger']['failedCleanup']==0


@pytest.mark.parametrize('bad',[dict(x='broken'),True,'../other','a?b',''])
def test_unusable_upload_receipt_never_turns_into_a_cleanup_target(owner,media_receiver,bad):
    d,srv=file_case(owner,media_receiver,assigned=bad)
    assert srv.calls==['upload']
    assert d['result']['capabilities']['media']['missing']==1
    assert d['evidence']['ledger']['uncertainUploads']==1


def test_previously_completed_media_not_lost_when_cleanup_raises(owner,media_receiver,monkeypatch):
    def failed(**kw):
        raise OSError('synthetic unavailable')
    monkeypatch.setattr(PB,'delete_temp_file',failed)
    d,srv=file_case(owner,media_receiver)
    assert d['evidence']['ledger']['failedCleanup']==1
    assert d['result']['capabilities']['media']['tested']==1
    assert srv.calls==['upload','model']


@pytest.mark.parametrize('bad',[dict(text={'unit':1}),dict(text=42),dict(text='OK',toolCalls=['bad']),
                              dict(text='OK',toolCalls=[dict(args={'x':2})])])
def test_bad_text_or_tool_payload_is_never_passed_to_grader(owner,monkeypatch,bad):
    monkeypatch.setattr(PB,'_http_call',lambda **kw:dict(bad))
    d=run(owner,preset='quick',identity=False,tools=True,endpoint=LOCAL)
    assert not d['evidence']['errors'] and not d['result']['ability']['tested']
    assert all(x['status']=='invalid_response' for x in d['evidence']['ledger']['entries'])


@pytest.mark.parametrize('where',['c1_overhead','c3_system','c5_canary','c6_retention'])
def test_non_tool_context_slot_does_not_grade_intermediate_tool_response(owner,monkeypatch,where):
    monkeypatch.setattr(PB,'_http_call',lambda **kw:dict(text='{}',toolCalls=[dict(name='test',args={})],promptTokens=12))
    d=run(owner,preset='quick',identity=False,context=True,selectedPollution=[where],endpoint=LOCAL)
    assert d['result']['environment']['missing']==1
    assert {x['status'] for x in d['evidence']['ledger']['entries']}=={'tool_pending'}


@pytest.mark.parametrize('where',['toolCalls','unrequestedToolCalls'])
def test_c4_observes_protocol_event_but_never_calls_it(owner,monkeypatch,where):
    def invoke(**opts):
        assert opts.get('capture_unrequested_tools') and not opts.get('tools')
        return dict(text='',**{where:[dict(name='unknown_private_name',args={})]})
    monkeypatch.setattr(PB,'_http_call',invoke)
    d=run(owner,preset='quick',identity=False,context=True,selectedPollution=['c4_ghost_tools'],endpoint=LOCAL)
    assert d['result']['environment']['items'][0]['protocolProof']
    assert d['evidence']['ledger']['attempts']==1 and 'unknown_private_name' not in E.canonical(d)


@pytest.mark.parametrize('protocol,shape',[
    ('openai',dict(choices=[dict(message=dict(role='user',content='OK'),finish_reason='stop')])),
    ('openai',dict(choices=[dict(message=dict(role='assistant',content=[dict(type='text',text={'x':1})]),finish_reason='stop')])),
    ('anthropic',dict(stop_reason='end_turn',content=[dict(type='text',text=dict(x=1))])),
    ('anthropic',dict(stop_reason='end_turn',role='user',content=[dict(type='text',text='OK')]))])
def test_unsupported_text_shape_or_role_not_scalarized(server,protocol,shape):
    endpoint,srv,_=server
    srv.reply=200,shape
    with pytest.raises((PB.ProbeProtocolError,PB.ProbeInvalidResponseError)):
        PB._http_call(protocol=protocol,endpoint=endpoint,api_key='',model=MODEL,prompt='OK',single_attempt=True)


@pytest.mark.parametrize('protocol',['openai','responses','anthropic','gemini'])
def test_compatibility_without_completion_marker_never_implies_verified_end(server,protocol):
    endpoint,srv,_=server
    srv.reply=200,dict(completion(protocol,None),id='test',responseId='test')
    data=PB._http_call(protocol=protocol,endpoint=endpoint,api_key='',model=MODEL,prompt='OK',single_attempt=True)
    assert data.get('terminalUnreported') is True


def test_output_scenario_shows_reservation_not_just_nominal_usage(owner):
    p=O.plan(owner,dict(model=MODEL,numericBudget=6,endpoint=LOCAL,preset='quick',
             inputPrice=2,outputPrice=8,retries=1,versionRefill=True,concurrency=2)).public
    f=p['forecast']
    assert f['numericOutputScenario']==10*8192 and f['numericCostScenario']==pytest.approx(.65936)
    assert f['secondsEstimate'][0]>=20 and f['textOutputEstimate']<f['numericOutputScenario']


@pytest.mark.parametrize('protocol',['openai','anthropic'])
def test_responses_fallback_on_other_protocol_is_not_equivalent(server,protocol):
    endpoint,srv,_=server
    srv.reply=200,dict(completion('responses','completed'),id='unit',model=MODEL)
    data=PB._http_call(protocol=protocol,endpoint=endpoint,api_key='',model=MODEL,prompt='OK',single_attempt=True)
    assert data['text']=='OK' and data['protocolMismatch'] is True
    assert not data['terminalUnreported']


def test_cross_protocol_reply_cannot_retain_calibrated_status(owner):
    from copy import deepcopy
    import fingerprint_analysis as A
    from tests_service_history import synthetic
    d=synthetic(owner)
    raw=deepcopy(d['evidence'])
    raw['ledger']['entries'][1]['protocolMismatch']=True
    s=A.samples(raw,d['result']['context'],[])[1]
    assert not s['independent'] and s['grade']=='B' and 'protocolMismatch' in s['reasons']


def test_b03_three_http_protocols_cli_desktop_cancel_accounting_and_last_completed(server, monkeypatch):
    """Verify 3 HTTP protocol stubs (openai/responses/anthropic) + simulated CLI + desktop guide
    with cancellation in-flight accounting, unknown price, progress.accounting, and lastCompleted."""
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    import backend_server as BS

    endpoint, srv, calls = server
    HEAD = {'X-Bench-Fingerprint': '1'}
    BASE = '/api/fingerprint/service/'

    state = BS.BenchBackendState(use_live_host=False, is_capture=True, auto_weather=False, allow_geo_sync=False)
    try:
        with TestClient(BS.create_app(state)) as client:
            def sp(op, body=None):
                r = client.post(BASE + op, json=body or {}, headers=HEAD)
                assert r.status_code == 200, r.text[:200]
                return r.json()

            # 1) 3 HTTP protocol stubs without price -> unknown_price, receipt + lastCompleted accurate
            for protocol, reason in (('openai', 'stop'), ('responses', 'completed'), ('anthropic', 'end_turn')):
                srv.reply = 200, dict(completion(protocol, reason), usage={'prompt_tokens': 15, 'completion_tokens': 5})
                params = dict(mode='http', protocol=protocol, endpoint=endpoint, model=MODEL,
                              preset='quick', identity=False, reasoning=True, maxRequests=2, concurrency=1)
                planned = sp('plan', params)
                assert planned['costMeta']['status'] == 'unknown_price'
                res = sp('run', dict(params, planId=planned['plan']['planId'],
                                     authorization=planned['authorization'], accept=True))
                rcpt = res['receipt']
                assert rcpt['dispatched'] == 2 and rcpt['succeeded'] == 2 and rcpt['invalid'] == 0
                assert rcpt['inFlight'] == 0 and rcpt['notDispatched'] == 0
                assert rcpt['costStatus'] == 'unknown_price' and rcpt['estimatedCost'] is None
                assert rcpt['cliProviderRequestsUnknown'] is False
                prog = sp('progress')['progress']
                assert prog['active'] is False
                lc = prog['lastCompleted']
                assert lc['planId'] == planned['plan']['planId']
                assert lc['reportId'] == res['report']['evidence']['id']
                assert lc['accounting']['dispatched'] == 2 and lc['accounting']['costStatus'] == 'unknown_price'

            # 2) HTTP cancellation while in-flight splits dispatched / succeeded / invalid / inFlight / notDispatched
            entered, go = threading.Event(), threading.Event()
            orig_http = PB._http_call
            def slow_http(**kw):
                entered.set()
                go.wait(10)
                return orig_http(**kw)
            monkeypatch.setattr(PB, '_http_call', slow_http)
            srv.reply = 200, completion('openai', 'stop')
            params_c = dict(mode='http', protocol='openai', endpoint=endpoint, model=MODEL,
                            preset='quick', identity=False, reasoning=True, maxRequests=4, concurrency=1)
            pl_c = sp('plan', params_c)
            with ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(sp, 'run', dict(params_c, planId=pl_c['plan']['planId'],
                                                  authorization=pl_c['authorization'], accept=True))
                try:
                    assert entered.wait(10)
                    p_live = sp('progress')['progress']
                    assert p_live['active'] is True and p_live['accounting']['inFlight'] == 1
                    assert p_live['accounting']['notDispatched'] == 3
                    assert client.post('/api/fingerprint/cancel', headers=HEAD, json={}).status_code == 200
                    assert sp('progress')['progress']['cancelling'] is True
                finally:
                    go.set()
                res_c = fut.result(timeout=15)
            monkeypatch.setattr(PB, '_http_call', orig_http)
            assert res_c['receipt']['dispatched'] == 1 and res_c['receipt']['notDispatched'] == 3
            assert res_c['receipt']['inFlight'] == 0 and res_c['receipt']['stop'] == 'cancelled'
            assert sp('progress')['progress']['lastCompleted']['stop'] == 'cancelled'

            # 3) Simulated CLI -> host_unobservable & cliProviderRequestsUnknown=True (NEVER local_free)
            monkeypatch.setattr(PB, '_cli_call', lambda **kw: dict(text='OK'))
            monkeypatch.setattr(state, 'use_live_host', True)
            monkeypatch.setattr(state, 'is_capture', False)
            monkeypatch.setattr(PB, 'allowed_cli_agents', lambda: ('codex',))
            params_cli = dict(mode='cli', cliAgent='codex', model=MODEL, preset='quick',
                              identity=False, reasoning=True, maxRequests=1)
            pl_cli = sp('plan', params_cli)
            assert pl_cli['costMeta']['status'] == 'host_unobservable'
            res_cli = sp('run', dict(params_cli, planId=pl_cli['plan']['planId'],
                                     authorization=pl_cli['authorization'], accept=True))
            assert res_cli['receipt']['costStatus'] == 'host_unobservable'
            assert res_cli['receipt']['cliProviderRequestsUnknown'] is True
            assert res_cli['receipt']['estimatedCost'] is None

            # 4) Desktop guide -> local_free & guide+receipt returned cleanly
            monkeypatch.setattr(state, 'use_live_host', False)
            monkeypatch.setattr(state, 'is_capture', True)
            params_desk = dict(mode='desktop', client='other', model='gpt-6.3-astra',
                               preset='quick', identity=False, media=True, selectedProbes=['image'])
            pl_d = sp('plan', params_desk)
            assert pl_d['costMeta']['status'] == 'local_free'
            res_d = sp('run', dict(params_desk, planId=pl_d['plan']['planId'],
                                   authorization=pl_d['authorization'], accept=True))
            assert 'guide' in res_d and res_d['receipt']['costStatus'] == 'local_free'
            assert res_d['receipt']['dispatched'] == 0
    finally:
        state.stop()
