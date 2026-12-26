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


def test_launch_default_is_offline_in_empty_tree(monkeypatch, tmp_path):
    import run_demo
    import backend_server
    calls = []
    class Halt(Exception): pass
    def start(**kw):
        calls.append(kw)
        raise Halt
    monkeypatch.setattr(run_demo, "DEMO", tmp_path)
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
    assert installed_opts["use_live_host"] is True
    assert installed_opts["allow_geo_sync"] is True
    assert installed_opts["auto_weather"] is False
    assert (installed_opts["initial_season"], installed_opts["initial_weather"]) == ("winter", "snowy")
    assert not installed_opts["is_capture"]
    assert calls[3]["use_live_host"] and not calls[3]["installed"]
    assert (calls[3]["initial_season"], calls[3]["initial_weather"]) == ("winter", "snowy")
    assert calls[3]["auto_weather"] is False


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


def test_icon_assignment_contract(tmp_path):
    """Detailed icon belongs on shortcuts/installer; minimalist icon belongs on sidebar, taskbar/window, and favicon."""
    import struct
    import installer_support

    def ico_sizes(path: Path) -> set[tuple[int, int]]:
        data = path.read_bytes()
        reserved, kind, count = struct.unpack_from('<HHH', data, 0)
        assert reserved == 0 and kind == 1 and count >= 6, path
        sizes: set[tuple[int, int]] = set()
        for idx in range(count):
            w, h = struct.unpack_from('<BB', data, 6 + idx * 16)
            sizes.add((w or 256, h or 256))
        return sizes

    minimal_ico = ROOT / 'app' / 'agent-bench.ico'
    detailed_ico = ROOT / 'installer' / 'AgentBench.ico'
    sidebar_png = ROOT / 'web' / 'agent-bench-icon.png'
    assert minimal_ico.is_file() and detailed_ico.is_file() and sidebar_png.is_file()
    assert minimal_ico.read_bytes() != detailed_ico.read_bytes()
    required = {(16, 16), (32, 32), (48, 48), (256, 256)}
    assert required <= ico_sizes(minimal_ico)
    assert required <= ico_sizes(detailed_ico)

    index_html = (ROOT / 'web' / 'index.html').read_text('utf-8')
    assert 'class="brand-badge-img" src="/static/agent-bench-icon.png"' in index_html

    run_demo_src = (ROOT / 'run_demo.py').read_text('utf-8')
    assert "'--icon', str(APP / 'agent-bench.ico')" in run_demo_src

    host_build = (ROOT / 'host' / 'build.ps1').read_text('utf-8')
    pos_minimal = host_build.find(r"app\agent-bench.ico")
    pos_detailed = host_build.find(r"installer\AgentBench.ico")
    assert 0 <= pos_minimal < pos_detailed

    # Shortcut helper must prefer the detailed icon over app/agent-bench.ico.
    (tmp_path / 'run_demo.py').write_text('', encoding='utf-8')
    (tmp_path / 'installer').mkdir()
    (tmp_path / 'app').mkdir()
    (tmp_path / 'installer' / 'AgentBench.ico').write_bytes(b'detailed')
    (tmp_path / 'app' / 'agent-bench.ico').write_bytes(b'minimal')
    spec = installer_support.launcher_command(tmp_path)
    assert Path(spec['icon']) == tmp_path / 'installer' / 'AgentBench.ico'
    (tmp_path / 'AgentBench.ico').write_bytes(b'detailed-installed')
    spec_installed = installer_support.launcher_command(tmp_path)
    assert Path(spec_installed['icon']) == tmp_path / 'AgentBench.ico'


def test_release_allowlist_excludes_local_state():
    import build_release
    paths=set(build_release.files('runtime'))
    assert {'app/tests/ui_smoke.py','web/snow.js','app/data/shared_detector.bin','host/BenchWebViewHost.exe'}<=paths
    assert not paths.intersection({'custom_providers.json','appearance.json','qa/local_proxy.py','demo_bridge.py'})
    assert not any(p.startswith(('qa/','evidence/','app/data/agent-logos/')) for p in paths)

