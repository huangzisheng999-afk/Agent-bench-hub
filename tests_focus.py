"""All services below are local test doubles. No real host or model lookup."""
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend_server import BenchBackendState,create_app
import bench_core as BC
import live_agents as LA
import ui_smoke as fx


@pytest.fixture()
def fake_host(monkeypatch):
    calls=[]
    class Local:
        def __init__(self, *, adapters, on_refresh):
            assert adapters and callable(on_refresh)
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

    monkeypatch.setattr('agent_registry.refresh_registry', lambda scan_host: {})
    monkeypatch.setattr(LA,'LiveAgentService',Local)
    monkeypatch.setattr(BC,'model_snapshot',lambda a,**kw: calls.append(a) or {'agent':a})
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
    from io import BytesIO
    import json
    from zipfile import ZipFile
    state,_=fake_host
    headers={'X-Bench-Design':'1'}
    baseline = json.loads(Path(__file__).with_name('controls-baseline.json').read_text('utf8'))
    buf = BytesIO()
    with ZipFile(buf, 'w') as zf:
        zf.writestr('manifest.json', json.dumps({'type': 'penpot/export-files', 'version': 1}))
        zf.writestr('files/f1/pages/p1.json', json.dumps({'name': 'Agent Bench · 按钮与窗口控制'}))
        for key, color in baseline.items():
            if not isinstance(color, str) or not color.startswith('#'):
                continue
            channel = 'stroke' if key == 'winring' else 'fill'
            radius = 8 if key == 'winring' else 10
            paint = {channel + 'Color': color, channel + 'Opacity': 1}
            if key == 'winring':
                paint['strokeWidth'] = 2
            shape = {
                'type': 'rect', 'name': f'[bench.ui.{key}]',
                'r1': radius, 'r2': radius, 'r3': radius, 'r4': radius,
                channel + 's': [paint],
            }
            zf.writestr(f'files/f1/pages/p1/{key}.json', json.dumps(shape))
    with TestClient(create_app(state),base_url='http://127.0.0.1:50011') as client:
        url='/api/focus/design'
        assert client.post(url).status_code==403
        assert client.post(url,headers={**headers,'sec-fetch-site':'cross-site'},content=buf.getvalue()).status_code==403
        assert client.post(url,headers=headers,content=b'not zip').status_code==422
        assert client.post(url,headers=headers,content=buf.getvalue()).json()=={'controls': {}}
        assert client.post('/api/models/refresh',json={'agent':'unknown'}).status_code==422

