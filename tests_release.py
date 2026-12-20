"""RC smoke contracts: no outside services or real agent state."""
import hashlib
import json
from pathlib import Path
import sys
import subprocess
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from threading import Thread

import pytest
from fastapi.testclient import TestClient
import agenthub_bridge as hub
import probe_runner as probes
from backend_server import BenchBackendState, create_app
import six_checks as six
import verify_report
from tests_six_checks import payload
import model_identifier

ROOT = Path(__file__).resolve().parent


@pytest.mark.parametrize("url", ["http://127.0.0.1:99000/v1","http://localhost:0",
                                 "http://localhost:", "http://u:p@localhost:80",
                                 "http://[bad", "not-a-url", "http://:8888"])
def test_invalid_models_before_transport(monkeypatch, url):
    def forbidden(*a, **kw):
        pytest.fail("invalid address reached transport")
    monkeypatch.setattr(probes.urllib.request, "urlopen", forbidden)
    with pytest.raises(ValueError):
        probes.fetch_endpoint_models(endpoint=url, allow_network=False)


def test_launch_default_is_offline_in_empty_tree(monkeypatch):
    import run_demo
    import backend_server
    calls = []
    class Halt(Exception): pass
    def start(**kw):
        calls.append(kw)
        raise Halt
    monkeypatch.setattr(backend_server, "BenchBackendState", start)
    for args in ([], ["--demo"], ["--installed"], ["--live"]):
        monkeypatch.setattr(sys, "argv", ["run_demo.py", *args])
        with pytest.raises(Halt):
            run_demo.main()
    for opts in calls[:2]:
        assert not opts["installed"]
        assert not opts["use_live_host"] and not opts["allow_geo_sync"] and not opts["auto_weather"]
        assert (opts["initial_season"],opts["initial_weather"]) == ("winter","snowy")
    installed_opts = calls[2]
    assert installed_opts["installed"] is True
    assert not installed_opts["use_live_host"]
    assert not installed_opts["allow_geo_sync"] and not installed_opts["auto_weather"]
    assert not installed_opts["is_capture"]
    assert calls[3]["use_live_host"] and not calls[3]["installed"]


def test_favicon_assets_and_empty_home():
    s=BenchBackendState(use_live_host=False,allow_geo_sync=False,auto_weather=False)
    try:
        with TestClient(create_app(s)) as c:
            icon=c.get('/favicon.ico')
            assert icon.status_code==200 and icon.content==(ROOT/'app/agent-bench.ico').read_bytes()
            assert icon.headers['content-type']=='image/x-icon'
            assert c.get('/api/ready').json()=={'ready':True}
            assert c.get('/api/bootstrap').json()['useLiveHost'] is False
            assert c.get('/api/fingerprint/bank').json()['summary']['customModels']==0
            r=c.post('/api/fingerprint/models',headers={'X-Bench-Fingerprint':'1'},
                     json={'endpoint':'http://127.0.0.1:99000/v1','apiKey':''})
            assert r.status_code==422
    finally:
        s.stop()


def test_empty_key_timeout_and_recovery():
    seen=[]
    class Slow(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):
            seen.append((self.path,self.headers.get('Authorization')))
            if self.path.startswith('/slow'):
                time.sleep(.9)
                return
            if self.path.startswith('/denied'):
                self.send_error(401,"Unauthorized")
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"test"}]}')
    with ThreadingHTTPServer(('127.0.0.1',0), Slow) as server:
        Thread(target=server.serve_forever,daemon=True).start()
        def fetch(path):
            return probes.fetch_endpoint_models(endpoint=f'http://127.0.0.1:{server.server_port}/'+path,api_key='',timeout=.12)
        try:
            start=time.monotonic()
            with pytest.raises(RuntimeError,match='超时'):
                fetch("slow")
            assert time.monotonic()-start < 2
            with pytest.raises(RuntimeError,match='HTTP 401') as e:
                fetch("denied")
            assert '<html' not in str(e.value).lower()
            assert fetch("ok")["models"]==['test']
            assert [path for path,_ in seen]==['/slow/models','/slow/models','/denied/models','/ok/models']
            assert all(token is None for _,token in seen)
        finally:
            server.shutdown()


def test_offline_provider_subprocess_and_pin(tmp_path,monkeypatch):
    provider=tmp_path/'provider.py'
    provider.write_text("""import sys,json
p=json.load(sys.stdin)
data={'catalog':{'projects':[{'name':'offline'}],'totals':{'n':1}},
      'files':{'files':[{'name':'README.md'}]},'check':{'level':'P1','path':p['args'].get('path')}}
print(json.dumps({'result':data[p['op']]}))
""",'utf8')
    monkeypatch.setattr(hub,"PROVIDER",provider)
    monkeypatch.setattr(hub,"LINK_HASH",hashlib.sha256(provider.read_bytes()).hexdigest())
    bridge=hub.AgentHubBridge(use_live_host=True)
    cat=bridge.get_catalog(force=True)
    assert cat['ok'] and cat['mode']=='live' and cat['data']['totals']['n']==1
    assert len(cat['data']['projects'])==1
    assert bridge.query_files({'q':'README'})['files'][0]['name']=='README.md'
    assert bridge.check_path(str(tmp_path))=={'level':'P1','path':str(tmp_path)}
    provider.write_text('raise SystemExit(1)','utf8')
    with pytest.raises(ValueError,match='摘要'):
        bridge.check_path(str(tmp_path))


def test_reject_forged_partial_even_with_rehashed_envelope(tmp_path,monkeypatch):
    owner=model_identifier.ModelIdentifier(custom_bank_path=tmp_path/'store.json',runs_store_path=tmp_path/'run.json')
    original=six.sample_set
    def partial(*args,**kwargs):
        from copy import deepcopy
        result=deepcopy(original(*args,**kwargs))
        result[2]['text']='1 2 3'
        return result
    monkeypatch.setattr(six,'sample_set',partial)
    run=owner.run_identification(payload(includeTokenizer=False),record=False)
    rec=json.loads(run['evidenceJSON'])
    assert rec['samplesValid']==4 and rec['calibration']['quality']=='partial'
    def verify():
        body=json.dumps(rec,ensure_ascii=False,sort_keys=True,separators=(',',':'))
        return verify_report.verify(dict(record=body,sha256=hashlib.sha256(body.encode()).hexdigest()))
    assert verify()['validNumbers']==4
    rec['canSnapshot']=True
    with pytest.raises(ValueError,match='快照'):verify()
    rec['canSnapshot']=False
    rec['calibration']['quality']='ok'
    with pytest.raises(ValueError,match='质量'):verify()


def test_release_allowlist_excludes_local_state():
    import build_release
    paths=set(build_release.files('runtime'))
    assert {'app/tests/ui_smoke.py','web/snow.js','app/data/shared_detector.bin','host/BenchWebViewHost.exe'}<=paths
    assert not paths.intersection({'custom_providers.json','appearance.json','qa/local_proxy.py','demo_bridge.py'})
    assert not any(p.startswith(('qa/','evidence/','app/data/agent-logos/')) for p in paths)

