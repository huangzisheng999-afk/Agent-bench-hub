"""RC boundaries, synthetic keys only. No live provider, history or network."""
import json
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import fingerprint_budget as B
import probe_runner as PB
import provider_presets as pp
from tests_service_api import backend, issue, post, HEAD
from tests_service_channels import saved
from tests_service_execution import server, completion
from tests_service_foundations import MODEL


def save(pid, url='https://one.invalid/v1', **changes):
    return pp.custom_settings(dict(action='save', id=pid, endpoint=url, **changes), live=True)['profile']


def test_shorthand_is_not_credential_consent(saved):
    pid, vault = saved
    pid = save(pid, '1234', apiKey='first')['id']
    with pytest.raises(ValueError, match='密钥'):
        save(pid, ':1235')
    assert vault == {pid:'first'}
    new = save(pid, ':1235', clearKey=True)
    assert new['id'] != pid and not vault
    with pytest.raises(ValueError):
        pp.resolve(dict(providerId=pid), live=True)


def test_rotation_failure_does_not_publish_metadata(saved, monkeypatch):
    pid, vault = saved
    original = pp.STORE_PATH.read_bytes()
    def fail(*args):
        raise RuntimeError('offline')
    monkeypatch.setattr(pp, '_vault_write', fail)
    with pytest.raises(RuntimeError):
        save(pid, name='uncommitted', apiKey='second')
    assert pp.STORE_PATH.read_bytes() == original and vault == {pid:'fixture'}


def test_replace_failure_discards_only_staged_key(saved, monkeypatch):
    pid, vault = saved
    def fail(*args):
        raise OSError('not replaced')
    monkeypatch.setattr(type(pp.STORE_PATH), 'replace', fail)
    with pytest.raises(OSError):
        save(pid, apiKey='second')
    assert vault == {pid:'fixture'}


@pytest.mark.parametrize('field,value', [('hasKey',False),('hasKey','true'),
                                            ('endpoint','https://other.invalid/v1'),('id','other')])
def test_corrupt_profile_never_rebinds_or_goes_anonymous(saved, field, value):
    pid, _ = saved
    data = json.loads(pp.STORE_PATH.read_bytes())
    data['profiles'][0][field] = value
    pp.STORE_PATH.write_text(json.dumps(data),encoding='utf8')
    with pytest.raises(ValueError):
        pp.resolve({},live=True)


def test_stale_editor_cannot_clear_a_rotated_credential(saved):
    pid, _ = saved
    old = pp.list_profiles(live=True)['profiles'][0].get('revision','')
    save(pid, apiKey='replacement')
    with pytest.raises(ValueError):
        save(pid, clearKey=True, expectedRevision=old)


def enable(state, monkeypatch):
    monkeypatch.setattr(state,'use_live_host',True)
    monkeypatch.setattr(state,'is_capture',False)


def test_two_instances_rotation_back_cannot_revive_grant(backend, saved, server, monkeypatch):
    c, state = backend
    enable(state, monkeypatch)
    url, srv, calls = server
    srv.reply = 200, completion('openai','stop')
    pid = save(saved[0],url,apiKey='first')['id']
    cfg = dict(providerId=pid,model=MODEL,preset='quick',identity=False,reasoning=True,maxRequests=1)
    prior = post(c,'run',issue(c,cfg))['report']
    grant = issue(c,cfg)
    before = len(calls)
    # Another Bench process, not the ASGI state which holds the grant.
    save(pid,url,apiKey='second')
    save(pid,url,apiKey='first')
    post(c,'run',grant,status=422)
    post(c,'plan',dict(cfg,parentId=prior['evidence']['id'],intent='repeat'),status=422)
    assert len(calls)==before
    current = post(c,'plan',cfg)['plan']
    assert current['binding']['channelId'] != prior['evidence']['plan']['binding']['channelId']


def test_stale_catalog_not_returned_after_rotation(backend, saved, monkeypatch):
    c, state = backend
    enable(state, monkeypatch)
    pid, _ = saved
    def slow(**kw):
        save(pid,apiKey='new')
        return dict(models=['stale-model'])
    monkeypatch.setattr(state.PB,'fetch_endpoint_models',slow)
    r=c.post('/api/fingerprint/models',headers=HEAD,json=dict(providerId=pid))
    assert r.status_code==422 and 'stale-model' not in r.text


@contextmanager
def delayed(mode):
    done=threading.Event()
    class Tail(BaseHTTPRequestHandler):
        def log_message(self,*a):
            pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            data=json.dumps(completion('openai','stop')).encode()
            if mode=='disconnect':
                self.send_response(200)
                self.send_header('Content-Length',str(len(data)+33))
                self.end_headers()
                self.wfile.write(data)
                return
            if mode=='headers':
                done.wait(.65)
            try:
                self.send_response(200)
                self.send_header('Content-Length',str(len(data)))
                self.end_headers()
                for chunk in (data[:5],data[5:10],data[10:]):
                    self.wfile.write(chunk)
                    if done.wait(.16):
                        return
            except OSError:
                pass
    with ThreadingHTTPServer(('127.0.0.1',0),Tail) as srv:
        t=threading.Thread(target=srv.serve_forever,kwargs={'poll_interval':.02})
        t.start()
        try:
            yield f'http://127.0.0.1:{srv.server_port}/v1'
        finally:
            done.set()
            srv.shutdown()
            t.join()


@pytest.mark.parametrize('mode',['tail','headers','disconnect'])
def test_wall_time_cancel_and_incomplete_body(mode):
    m=B.Meter(B.options({},1))
    with delayed(mode) as endpoint:
        if mode=='headers':
            threading.Timer(.08,m.cancel.set).start()
        start=time.monotonic()
        try:
            m.call(PB._http_call,'slow',protocol='openai',endpoint=endpoint,api_key='',model=MODEL,
                   timeout=.24 if mode=='tail' else 2)
        except (RuntimeError,TimeoutError):
            pass
        elapsed=time.monotonic()-start
    e=m.entries[0]
    print('wall',mode,elapsed,e['status'])
    assert elapsed<(.4 if mode=='headers' else .31)
    assert e['status']==dict(tail='timeout',headers='cancelled',disconnect='transport')[mode]
    assert len(m.entries)==1


@pytest.mark.parametrize('finish,content,reasoning,want',[
    ('length','','thinking','reasoning_limit'),('length','part','','output_limit'),
    ('content_filter','','','filtered'),('stop','','thinking','reasoning_only'),
    ('stop','<think>private unfinished','','unseparated_reasoning'),('stop','','','empty_final')])
def test_distinct_end_diagnostics(server, finish, content, reasoning, want):
    url,srv,_=server
    body=completion('openai',finish)
    body['choices'][0]['message'].update(content=content,reasoning_content=reasoning)
    srv.reply=200,body
    m=B.Meter(B.options({},1))
    with B.track('numbers'):
        try:
            m.call(PB._http_call,'end',protocol='openai',endpoint=url,api_key='',model=MODEL)
        except PB.ProbeEmptyResponse:
            pass
    assert m.entries[0].get('endCause')==want
    assert m.entries[0]['status'] in B.UNSCORABLE
    assert 'private unfinished' not in json.dumps(m.entries)



def test_no_late_retry_on_short_remaining_deadline(server):
    url, srv, calls=server
    srv.reply=503,dict(error='temporarily unavailable')
    count=len(calls)
    start=time.monotonic()
    with pytest.raises(TimeoutError):
        PB._http_call(protocol='openai',endpoint=url,model=MODEL,api_key='',deadline=start+.45)
    assert len(calls)==count+1 and time.monotonic()-start<.55


def test_tls_handshake_deadline():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0))
        listener.listen()
        listener.settimeout(2)
        done=threading.Event()
        def stall():
            with listener.accept()[0]:
                done.wait(1.5)
        thread=threading.Thread(target=stall)
        thread.start()
        m=B.Meter(B.options({},1))
        try:
            with pytest.raises(TimeoutError):
                m.call(PB._http_call,'TLS',protocol='openai',model=MODEL,
                       endpoint=f'https://127.0.0.1:{listener.getsockname()[1]}/v1',api_key='',timeout=.4)
            assert m.entries[0]['status']=='timeout' and m.entries[0]['elapsedMs']<950
        finally:
            done.set()
            thread.join()


def test_queued_call_stops_without_admission():
    m=B.Meter(B.options(dict(concurrency=1),2))
    ready=threading.Event()
    finish=threading.Event()
    def first(**kw):
        ready.set()
        finish.wait(2)
        return dict(text='fixture')
    t=threading.Thread(target=m.call,args=(first,'first'))
    t.start()
    try:
        assert ready.wait(1)
        m.deadline=time.monotonic()+.09
        with pytest.raises(B.Stopped):
            m.call(lambda **kw: pytest.fail('late call'),'queued')
        assert len(m.entries)==1 and m.stop()=='deadline' and not finish.is_set()
        assert t.is_alive()
    finally:
        finish.set()
        t.join()


def test_old_profile_read_and_rotation(saved):
    pid='cp_1234abcd'
    vault=saved[1]
    vault[pid]='legacy'
    pp.STORE_PATH.write_text(json.dumps(dict(activeId=pid,profiles=[
        dict(id=pid,endpoint='https://one.invalid/v1',hasKey=True,name='old')])),encoding='utf8')
    assert pp.resolve(dict(providerId=pid),live=True)['apiKey']=='legacy'
    assert save(pid,name='same')['id']==pid
    assert save(pid,apiKey='new')['revision']!=pid and pid not in vault
    assert pp.resolve(dict(providerId=pid),live=True)['apiKey']=='new'


def test_explicit_empty_selection_is_not_default(saved):
    with pytest.raises(ValueError):
        pp.resolve(dict(providerId=''),live=True)


def test_disjoint_process_writers_do_not_lose_profiles(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    file=tmp_path/'test.json'
    script="""
import sys,time
sys.path.insert(0,sys.argv[1])
import provider_presets as pp
original=pp._save_store
def slow(*a,**k):
    time.sleep(.16)
    return original(*a,**k)
pp._save_store=slow
for i in range(2):
    pp.custom_settings(dict(action='save',endpoint=str(int(sys.argv[2])+i)),live=True)
"""
    env=dict(os.environ,AGENT_BENCH_PROVIDERS_FILE=str(file))
    children=[subprocess.Popen([sys.executable,'-I','-B','-c',script,str(Path(pp.__file__).parent),port],
                               env=env) for port in ('4101','4201')]
    assert [child.wait(timeout=20) for child in children]==[0,0]
    assert len(json.loads(file.read_bytes())['profiles'])==4


def test_revoked_between_two_sends(backend, saved, server, monkeypatch):
    c,state=backend
    enable(state,monkeypatch)
    url,srv,calls=server
    srv.reply=200,completion('openai','stop')
    pid=save(saved[0],url,apiKey='first')['id']
    cfg=dict(providerId=pid,model=MODEL,preset='quick',identity=False,reasoning=True,
             maxRequests=3,concurrency=1)
    before=len(calls)
    original=PB._http_call
    def once(**kw):
        answer=original(**kw)
        pp.custom_settings(dict(action='delete',id=pid),live=True)
        return answer
    monkeypatch.setattr(PB,'_http_call',once)
    doc=post(c,'run',issue(c,cfg))['report']
    assert len(calls)==before+1 and doc['evidence']['ledger']['stop']=='cancelled'
    import fingerprint_verify as FV
    assert FV.verify(doc)['L2']


def test_webview_fixture_import_does_not_require_tk():
    """The official embedded runtime has no Tk; only the Tk smoke CLI needs it."""
    import subprocess
    import sys
    from pathlib import Path
    path=Path(__file__).resolve().parent/'app'/'tests'
    result=subprocess.run([sys.executable,'-I','-B','-c',
        "import sys;sys.modules['tkinter']=None;sys.path.insert(0,sys.argv[1]);"
        "import ui_smoke;assert callable(ui_smoke.build_fixture)",str(path)],
        capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr
