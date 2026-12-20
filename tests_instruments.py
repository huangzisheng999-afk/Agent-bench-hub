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
