"""Offline checks for the pair shared by Monitor, Personalize and F4."""
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient
import pytest

from backend_server import BenchBackendState, create_app
import instrument_design as inst
from focus_design import read_focus

HERE = Path(__file__).resolve().parent
DESIGN = HERE / 'bench-sunny-cloudy.penpot'


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME',str(tmp_path/'home'))
    state=BenchBackendState(initial_weather='clear-day',auto_weather=False,
                            use_live_host=False,allow_geo_sync=False,is_capture=True)
    try:
        with TestClient(create_app(state),base_url='http://127.0.0.1:50087') as client:
            yield state,client,tmp_path
    finally:
        state.stop()


def test_sunny_cloudy_styles_and_data_are_independent(offline):
    state,c,_=offline
    boot=c.get('/api/bootstrap').json()
    assert boot['cloudVariant']=='c'
    art=boot['instruments']
    assert art['styles']==inst.defaults()
    assert art['rays'].count('M')==8 and art['cloud'].startswith('M')
    assert [art['variants'][k][1] for k in 'abc']==[166,153,112]
    sun=art['styles']['clear-day']
    assert sun['speed']['period']['seconds']==20
    assert sun['speed']['progress']==sun['context']['progress']==dict(color='#6f9279',tip='#f59e0b',width=14)
    assert sun['speed']['beam-inner']['alpha']==68/255
    assert sun['speed']['beam-outer']['alpha']==44/255
    assert 'beam-inner' not in sun['context']
    cloud=art['styles']['cloudy']
    assert cloud['fps']==60 and cloud['speed']['track']['color']=='#dce6da'
    for layout in 'acb':
        assert c.post('/api/theme',json={'cloudVariant':layout}).status_code==200
        assert c.get('/api/bootstrap').json()['cloudVariant']==layout
    assert not state.use_live_host and state.weather=='clear-day'
    for weather in ('cloudy','clear-day'):
        assert c.post('/api/theme',json={'weather':weather,'season':'spring'}).status_code==200
        for mode,speed,ctx in [('zero',0,0),('missing',None,None),('warning',76.4,.88),('normal',76.4,.372)]:
            view=c.post('/api/demo/state',json={'state':mode}).json()['view']
            assert view['speed']['tps']==speed and view['tokens']['context_ratio']==ctx


def test_layout_preference_does_not_change_weather(offline):
    state,c,tmp=offline
    state.preference=tmp/'synthetic-pref.json'
    state.auto_weather=True  # no geo service or synchronization enabled
    for bad in (None,'abc','',{},'d',True):
        assert c.post('/api/theme',json={'cloudVariant':bad}).status_code==422
    assert c.post('/api/theme',json={'cloudVariant':'b','weather':'snowy'}).status_code==422
    assert not state.preference.exists()
    assert c.post('/api/theme',json={'cloudVariant':'a'}).json()=={'cloudVariant':'a'}
    assert json.loads(state.preference.read_text('utf8'))==dict(
        season='spring',weather='clear-day',auto=True,cloudVariant='a',rainIntensity='moderate')


def test_layer_round_trip(offline):
    state,c,tmp=offline
    blob=DESIGN.read_bytes()
    with ZipFile(BytesIO(blob)) as archive:
        assert archive.testzip() is None
        assert all(f.endswith('.json') for f in archive.namelist())
        shapes=[json.loads(archive.read(f)) for f in archive.namelist() if f.count('/')==4]
        assert sum(1 for obj in shapes if inst.TAG.search(obj['name']))==58
        assert not any(obj.get('type')=='image' for obj in shapes)
    assert read_focus(blob)=={'instruments':inst.board_defaults()}
    url='/api/focus/design'
    headers={'x-bench-design':'1'}
    state.preference=tmp/'must-not-be-created'
    assert c.post(url,content=blob).status_code==403
    assert c.post(url,content=blob,headers={**headers,'sec-fetch-site':'cross-site'}).status_code==403
    assert c.post(url,content=blob,headers=headers).json()=={'instruments':inst.board_defaults()}
    assert not state.preference.exists()


def invalid_blob(role, mutate):
    buf=BytesIO()
    found=False
    with ZipFile(DESIGN) as src,ZipFile(buf,'w',ZIP_DEFLATED) as dst:
        for name in src.namelist():
            raw=src.read(name)
            if ('[bench.dial.'+role+']').encode() in raw:
                obj=json.loads(raw)
                mutate(obj)
                raw=json.dumps(obj).encode()
                found=True
            dst.writestr(name,raw)
    assert found
    return buf.getvalue()


def span(o):
    return o['content']['children'][0]['children'][0]['children'][0]


@pytest.mark.parametrize('role,mutate',[
    ('clear-day.speed.period',lambda o:span(o).update(text='NaN')),
    ('clear-day.speed.progress',lambda o:o['strokes'][0].update(strokeWidth=25)),
    ('clear-day.context.sun-core',lambda o:o['strokes'][0].update(strokeColor='not-a-color')),
    ('clear-day.speed.beam-outer',lambda o:o.update(opacity=1.1)),
    ('cloudy.motion.fps',lambda o:span(o).update(text='90')),
    ('cloudy.c.front',lambda o:o.update(opacity=-1)),
    ('cloudy.context.value',lambda o:span(o).update(fontSize='200')),
    ('cloudy.speed.needle',lambda o:o.update(name='unbound')),
    ('cloudy.speed.needle',lambda o:o.update(name='[bench.dial.cloudy.speed.hub]',type='circle')),
    ('cloudy.context.status',lambda o:o.update(content={})),
])
def test_invalid_color_opacity_motion_or_binding_rejected(offline,role,mutate):
    _,c,_=offline
    response=c.post('/api/focus/design',content=invalid_blob(role,mutate),headers={'x-bench-design':'1'})
    assert response.status_code==422


def test_native_frames_follow_the_original_svg_geometry():
    """Compare a real mounted frame with the independent bundled cloud math."""
    import math
    import ui_cloudy
    records=json.loads((HERE/'evidence/gauges/native-scenes.json').read_text('utf8'))
    for r in records[:4]:
        for d in r['dials']:
            by_role={item['role']:item for item in d['scene']}
            is_ring=d['side']=='context'
            assert d['width']==272
            assert len(by_role['major']['lines'])==5 and len(by_role['minor']['lines'])==40
            assert by_role['progress']['width']==by_role['track']['width']==14
            assert by_role['progress']['r']==by_role['track']['r']==105
            assert ('needle' in by_role)!=is_ring
            if r['weather']=='clear-day':
                angle=by_role['progress']['to']
                core=by_role['sun-core']
                assert core['x']==pytest.approx(121.5*math.cos(angle))
                assert core['y']==pytest.approx(121.5*math.sin(angle))
                assert by_role['sun-rays']['source'].count('M')==8
                assert ('beam-inner' in by_role)!=is_ring
                continue
            phase=d['motionTime']/3*ui_cloudy.STEPS
            clouds=list(ui_cloudy.layout(r['variant'],(0,0),105,220 if is_ring else 200,
                                          -260 if is_ring else -220,d['shown'],1,phase,ring=is_ring))
            for depth in ('behind','front'):
                expected=[c for c in clouds if c.depth==depth]
                actual=[item for item in d['scene'] if item['role']==depth]
                assert len(actual)==len(expected)
                for a,b in zip(actual,expected):
                    assert a['source']==ui_cloudy.CLOUD_PATH
                    assert (a['x'],a['y'],a['scale']*128,a['reveal'])==pytest.approx((b.x,b.y,b.width,b.reveal))


def test_bound_layers_control_style_not_numbers():
    """Editing sample text must not change a monitored value."""
    blob=invalid_blob('clear-day.speed.value',lambda obj:span(obj).update(text='98765.4'))
    assert read_focus(blob)=={'instruments':inst.board_defaults()}
