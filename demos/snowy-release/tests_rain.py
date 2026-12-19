"""Offline contract and native scene assertions; never load an interactive Bench."""
import json
import math
import subprocess
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from backend_server import BenchBackendState, create_app
from fastapi.testclient import TestClient
from focus_design import read_focus
from instrument_design import board_defaults, TAG
from run_demo import read_appearance
import geo_weather as gw
import ui_theme
from ui_weather_palette import WEATHER_ORDER, WEATHER_META
from palette import palette, SKY, HUES
from test_personalize import _contrast

HERE = Path(__file__).resolve().parent
# Avoid the namespace package also called app in standalone pytest.
BenchApp = run_path(str(HERE/'app/app.py'))['BenchApp']
ARCHIVE = HERE/'bench-rainy-anime-droplets.penpot'
OLD = ('foggy','thunderstorm')


@pytest.mark.parametrize('weather', [*OLD,'invalid',[],None])
def test_preference_fallbacks(tmp_path, weather, monkeypatch):
    pref=tmp_path/'appearance.json'
    pref.write_text(json.dumps(dict(weather=weather,season='winter',rainIntensity='invalid')))
    assert read_appearance(pref,'spring','rainy')==('winter','clear-day',False,'c','moderate')
    stub=SimpleNamespace(_prefs_path=lambda:pref, _weather_mode='rainy', configure=lambda **kw:None)
    monkeypatch.setattr(ui_theme,'apply_weather_palette',lambda *a,**k:None)
    BenchApp._load_ui_preferences(stub)
    assert stub._weather_mode=='clear-day' and stub._cloud_variant is None


def test_invalid_theme_and_independent_precipitation(tmp_path):
    state=BenchBackendState(initial_weather=OLD[0],auto_weather=False,allow_geo_sync=False,is_capture=True)
    try:
        state.preference=tmp_path/'appearance.json'
        state.auto_weather=True
        with TestClient(create_app(state)) as c:
            assert state.weather=='clear-day'
            state.weather=OLD[1]
            assert c.get('/api/bootstrap').json()['weather']=='clear-day'
            for bad in (*OLD,'hurricane','',None,[],{},True):
                for key in ('weather','rainIntensity'):
                    assert c.post('/api/theme',json={key:bad}).status_code==422
                state._on_geo_snapshot(dict(weather=bad,season='spring'))
                assert state.weather=='clear-day' and state.geo_snapshot['weather'] is None
            assert not state.preference.exists()
            state._on_geo_snapshot(dict(weather='rainy',season='autumn'))
            for level in gw.RAIN_LEVELS:
                assert c.post('/api/theme',json={'rainIntensity':level}).status_code==200
                boot=c.get('/api/bootstrap').json()
                assert boot['rainIntensity']==level and boot['autoWeather'] and boot['weather']=='rainy'
                assert read_appearance(state.preference,'spring','snowy')==('autumn','rainy',True,'c',level)
    finally:
        state.stop()


@pytest.mark.parametrize('season', HUES)
@pytest.mark.parametrize('weather', SKY)
def test_web_contrast(season,weather):
    assert tuple(SKY)==gw.VALID_WEATHERS==WEATHER_ORDER==tuple(WEATHER_META)
    t=palette(season,weather)
    for text in ('ink','muted','faint','warning','accentText'):
        for paper in ('bg','surface'):
            assert _contrast(t[text],t[paper]) >= 4.5
    assert _contrast(t['sourceSelectionInk'],t['sourceChipSelected'])>=4.5


RAIN = {'streak','impact','film','bead','glint','splash','drip','wake'}
DIAL = {'track','rim','major','minor','progress','needle','counterweight','hub',
        'pin','label','value','unit','status'}


def nearest(a,b):
    """Project the origin onto the closed segment, not just its endpoints."""
    x,y=a
    dx,dy=b[0]-x,b[1]-y
    f=max(0,min(1,-(x*dx+y*dy)/(dx*dx+dy*dy or 1)))
    return math.hypot(x+f*dx,y+f*dy)


def assert_exterior(parts, width, half=136):
    outer=105+width/2
    for cmd in parts:
        role=cmd['role']
        if role in DIAL:
            continue
        assert role in RAIN, role
        assert 0<=cmd['opacity']<=1
        if cmd['kind']=='lines':
            # A round-capped and round-joined polyline is a union of capsules.
            dist=min(nearest(a,b) for line in cmd['lines'] for a,b in zip(line,line[1:]))-cmd['width']/2
            assert all(abs(x)+cmd['width']/2<half and abs(y)+cmd['width']/2<136
                       for line in cmd['lines'] for x,y in line)
        elif cmd['kind']=='polygon':
            pts=cmd['points']
            pad=(cmd.get('width') or 0)/2
            dist=min(nearest(pts[i],pts[(i+1)%len(pts)]) for i in range(len(pts)))-pad
            assert all(abs(x)+pad<half and abs(y)+pad<136 for x,y in pts)
        elif cmd['kind']=='circle':
            dist=math.hypot(cmd['x'],cmd['y'])-cmd['r']
            assert max(abs(cmd['x']),abs(cmd['y']))+cmd['r']<136
        else:
            assert cmd['kind']=='arc' and role=='film'
            dist=cmd['r']-cmd['width']/2
        assert dist>=outer+(2 if role=='streak' else 0)-1e-7, (role,dist,outer,cmd)


def test_native_rain_keyframes():
    scenes=json.loads((HERE/'evidence/rain/scenes.json').read_text('utf8'))
    assert [r['intensity'] for r in scenes[:3]]==list(gw.RAIN_LEVELS)
    for side in (0,1):
        counts=[]
        for r in scenes:
            d=r['dials'][side]
            parts=d['scene']
            roles=[cmd['role'] for cmd in parts]
            counts.append((roles.count('streak'),roles.count('bead'),sum(k in RAIN for k in roles)))
            assert {'streak','value','status','unit'}<=set(roles)
            bg=next(o['fill'] for o in r['layers'] if o.get('mode')==d['side'])
            width=next(o['width'] for o in parts if o['role']=='track')
            half=round(d['w'])*136/d['width']
            assert_exterior(parts,width,half)
            if r['target'].startswith('spring-'):
                assert half>260 and d['width']==272
                for sign in (1,-1):
                    # On each flank there must be rain beyond the original square.
                    assert any(c['role']=='streak' and c['lines'][0][0][0]*sign>165 for c in parts)
            if d['shown']==0:
                assert not {'needle','hub','progress','counterweight'}.intersection(roles)
                assert RAIN.intersection(roles)=={'streak'} and roles.count('streak')<=4
                assert d['available']==(r['target']=='zero')
            else:
                assert ('needle' in roles)==(not side)
                assert roles.index('progress')<roles.index('bead')<roles.index('value')
                assert {'glint','film'}<=set(roles)
            for item in parts:
                if item['kind']=='text':
                    assert not item.get('halo')
                    assert _contrast(item['fill'],bg)>=4.5
        for light,moderate,heavy in zip(*counts[:3]):
            assert light<moderate<heavy


def test_motion_envelopes():
    """Exercise the shipped JS at three editable widths and multiple phases.
    Includes a moving progress edge, full turns, short arcs and both empty states.
    """
    code="""
    global.window=global;
    require('./web/rain.js');
    require('./web/instruments.js');
    const data={styles:require('./instrument-design.json'),variants:{}};
    const rad=Math.PI/180;
    for(const speed of [false,true]) for(const width of [3,14,20])
    for(const level of ['light','moderate','heavy']) {
      const start=(speed?160:140)*rad, sweep=(speed?220:260)*rad;
      const side=speed?'speed':'context';
      const presets=['spring','summer','autumn','winter'].map(season=>
        BenchInstruments.resolve(data,'rainy','c',{width},{},level,season));
      for(let i=0;i<120;i++) {
        const instrument=presets[i%4],p=instrument.style[side];
        const fraction=i<2?0:Math.min(1,(i-1)/90);
        const dial={speed,available:i!==0,start,sweep,end:start+sweep*fraction,
          theme:{instrument,warning:'#983a10',faint:'#505d53'},weather:'rainy',
          rainHalfWidth:[136,184,280,375][i%4],motionTime:i/17,scale:1,warning:!speed&&fraction>=.8};
        const scene=BenchInstruments.compose(dial);
        if(i===0 && JSON.stringify(scene)!==JSON.stringify(BenchInstruments.compose(dial)))
          throw Error('non-deterministic rain');
        console.log(JSON.stringify([dial.rainHalfWidth,width,fraction,start,dial.end,p.card.color,scene]));
      }
    }
    """
    output=subprocess.check_output(['node','-e',code],cwd=HERE,encoding='utf8')
    frames=output.splitlines()
    assert len(frames)==2160
    seen=set()
    for frame in frames:
        half,width,fraction,start,end,bg,parts=json.loads(frame)
        assert_exterior(parts,width,half)
        if fraction in (.5,1) and any(c['role']=='needle' for c in parts):
            # No pointer through the 100 or 200 scale mark.
            for cmd in parts:
                if cmd['role']=='needle':
                    radii=[math.hypot(*pt) for pt in cmd['points']]
                    assert max(radii)<73 or min(radii)>85
        for cmd in parts:
            role=cmd['role']
            if role in RAIN:
                seen.add(role)
            if role=='film':
                assert start<=cmd['from']+1e-8 and cmd['to']<=end+1e-8
            if role=='splash' and cmd['kind']=='lines':
                x,y=cmd['lines'][0][6]
                angle=math.atan2(y,x)%(2*math.pi)
                assert max(start,math.pi)<angle<min(end,2*math.pi)
            if role=='text':
                assert not cmd.get('halo') and _contrast(cmd['fill'],bg)>=4.5
            if not fraction:
                assert role in {'track','rim','major','minor','value','unit','status','label','streak'}
    assert seen==RAIN


def test_card_flow_and_drip_cycles():
    """Check both wings over time, not just at the still used by the board."""
    code="""
    global.window=global;
    require('./web/rain.js');
    const style=require('./instrument-design.json').rainy;
    for(const speed of [true,false]){
      const p=style[speed?'speed':'context'];
      const start=(speed?160:140)*Math.PI/180;
      const end=start+(speed?220*.382:260*.88)*Math.PI/180;
      for(let i=0;i<240;i++){
        const d={speed,available:true,start,end,rainHalfWidth:280,motionTime:i/60,
          theme:{instrument:{style,intensity:'heavy'}}};
        console.log(JSON.stringify(BenchRain.layers(d,p)));
      }
    }
    """
    frames=subprocess.check_output(['node','-e',code],cwd=HERE,encoding='utf8').splitlines()
    assert len(frames)==480
    for side in range(2):
        coverage=[0,0]
        released=[]
        touched=set()
        for frame in frames[240*side:240*(side+1)]:
            parts=json.loads(frame)
            assert_exterior(parts,14,280)
            touched.update(cmd['role'] for cmd in parts)
            for i,sign in enumerate((-1,1)):
                coverage[i]+=any(c['role']=='streak' and c['opacity']>.06 and
                                 c['lines'][0][0][0]*sign>150 for c in parts)
            released.extend(c['y'] for c in parts if c['role']=='drip' and c['x']<0)
        assert min(coverage)>230
        assert RAIN<=touched
        assert max(released)-min(released)>23


def test_native_rain_export_and_no_writeback():
    assert read_focus(ARCHIVE.read_bytes())=={'instruments':board_defaults(True)}
    with ZipFile(ARCHIVE) as z:
        shapes=[json.loads(z.read(f)) for f in z.namelist() if f.count('/')==4]
    assert not any(o['type']=='image' for o in shapes)
    assert len(shapes) < 1320
    assert sum(bool(TAG.search(o['name'])) for o in shapes)==64


def test_rain_timeline_and_penpot():
    frames=json.loads((HERE/'evidence/rain/timeline.json').read_text('utf8'))
    assert [f['title'] for f in frames]==['接近','撞击','汇聚','滑落','悬停','拉丝','滴落']
    heads=[]
    for frame in frames:
        assert_exterior(frame['scene'],14,280)
        heads.extend(o for o in frame['scene'] if o.get('event')==0)
    assert [h['stage'] for h in heads]==['hit','slide','slide','pool','neck','fall']
    assert all(a['y']<b['y'] and a['r']<=b['r'] for a,b in zip(heads,heads[1:]))
    with ZipFile(ARCHIVE) as f:
        shapes=[json.loads(f.read(n)) for n in f.namelist() if n.count('/')==4]
    assert sum(o['type']=='frame' for o in shapes)==11
    names={o['name'] for o in shapes}
    for frame in frames:
        assert '阶段 · '+frame['title'] in names
    crowns=[o for o in shapes if '弧形水花' in o['name'] and o['type']=='path']
    assert crowns and all(len(o['content'])==13 for o in crowns)


@pytest.mark.parametrize('param,value',[('gust','-1'),('gust','33'),('swell','61'),('swell','NaN'),
                                        ('delay','801'),('delay','1.5'),('hold','79'),('hold','551')])
def test_invalid_flow_values_rejected(param,value):
    from instrument_design import read_instruments
    with ZipFile(ARCHIVE) as src:
        shapes=[json.loads(src.read(n)) for n in src.namelist() if n.count('/')==4]
    match,=[o for o in shapes if o['name'].endswith('.flow.'+param+']')]
    match['content']['children'][0]['children'][0]['children'][0]['text']=value
    with pytest.raises(ValueError):
        read_instruments(shapes,rain=True)


def test_reproducible_rain_and_timing():
    data=json.loads(subprocess.check_output(['node','check_rain_motion.js'],cwd=HERE))
    assert data['frames']==18000
    for key in gw.RAIN_LEVELS:
        stats=data[key]
        assert .28<=stats['lagSeconds']<=.46 and stats['windCorrelation']>.95
        assert stats['densityCorrelation']>.4 and stats['simultaneousFraction']<.32
        for side in ('speed','context'):
            assert stats[side]['gapCV']>.1
    (HERE/'evidence/rain/motion.json').write_text(json.dumps(data,indent=2),'utf8')

