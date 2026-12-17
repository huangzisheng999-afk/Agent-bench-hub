"""All services below are local test doubles. No real host or model lookup."""
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend_server import BenchBackendState,create_app
import bench_core as BC
import live_agents as LA
import offline_fixtures as fx


@pytest.fixture()
def fake_host(monkeypatch):
    calls=[]
    class Local:
        def __init__(self,on_refresh):
            self.notify=on_refresh
            self.data=fx.live_fixture()
        def start(self):
            calls.append('start')
            self.notify(1)
        def refresh_once(self):
            calls.append('refresh')
        def snapshot(self):
            return self.data
        def stop(self):
            pass

    monkeypatch.setattr(LA,'LiveAgentService',Local)
    monkeypatch.setattr(BC,'model_snapshot',lambda a,**kw: calls.append(a) or {'agent':a})
    monkeypatch.setattr('backend_server.SuperagentBridge',lambda *args: None)
    state=BenchBackendState(use_live_host=True,auto_weather=False,allow_geo_sync=False)
    try:
        yield state,calls
    finally:
        state.stop()


def test_cold_start_and_socket(fake_host):
    state,calls=fake_host
    assert calls==['start']
    assert state.build_models_payload()['inflight']
    with TestClient(create_app(state)) as client:
        assert client.get('/api/ready').json()=={'ready':True}
        assert calls==['start']
        with client.websocket_connect('/ws') as ws:
            for _ in range(15):
                msg=ws.receive_json()
                if msg['type']=='models' and not msg['models']['inflight']:
                    break
            assert not state.build_models_payload()['inflight']
            assert sorted(calls[1:])==sorted(BC.AGENTS)


def test_catalog_read_error_keeps_last_good_state(fake_host,monkeypatch):
    state,_=fake_host
    state.models['codex']={'agent':'codex','default_model':'last-good'}
    release=threading.Event()
    done=threading.Event()
    def fail(*a,**kw):
        release.wait(2)
        raise OSError('test')
    monkeypatch.setattr(BC,'model_snapshot',fail)
    state.broadcast=lambda msg: done.set() if msg.get('toast') else None
    assert not state.trigger_models_refresh()['coalesced']
    assert state.trigger_models_refresh()['coalesced']
    assert state.trigger_models_refresh(agent='codex')['coalesced']
    release.set()
    assert done.wait(4)
    assert not state._loading_agents and not state._models_refresh_inflight
    assert state.models['codex']['default_model']=='last-good'


def test_unavailable_and_zero_are_distinct():
    state=BenchBackendState(is_capture=True)
    try:
        state.demo_state='missing'
        empty=state.build_monitor_payload()
        state.demo_state='zero'
        zero=state.build_monitor_payload()
        assert not empty['speedSeries'] and not empty['ctxSeries']
        assert zero['speedSeries']==[0] and zero['ctxSeries'][-1]==0
        assert zero['view']['speed']['available']
        assert not empty['view']['speed']['available']
        assert state.build_task_detail('session:'+zero['view']['agent_id'])['title']==zero['view']['title']
    finally:
        state.stop()


def test_design_readonly_and_scope(fake_host):
    state,_=fake_host
    headers={'X-Bench-Design':'1'}
    with TestClient(create_app(state),base_url='http://127.0.0.1:50011') as client:
        url='/api/focus/design'
        assert client.post(url).status_code==403
        assert client.post(url,headers=headers,content=b'not zip').status_code==422
        from io import BytesIO
        from zipfile import ZipFile
        bad = BytesIO()
        with ZipFile(bad, 'w') as archive:
            archive.writestr('manifest.json', '{"version":1,"type":"penpot/export-files"}')
        assert client.post(url,headers=headers,content=bad.getvalue()).status_code == 422
        assert client.post('/api/models/refresh',json={'agent':'unknown'}).status_code==422
