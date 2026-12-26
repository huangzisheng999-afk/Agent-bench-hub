"""Offline contract, geometry exterior, and native Penpot assertions for minimalist anime snow."""
import json
import math
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest
from focus_design import read_focus
from instrument_design import board_defaults, read_instruments, TAG
import geo_weather as gw
from test_personalize import _contrast

HERE = Path(__file__).resolve().parent

SNOW = {'flake', 'crystal', 'drift', 'shade', 'sparkle', 'glint'}
DIAL = {'track', 'rim', 'major', 'minor', 'progress', 'needle', 'counterweight', 'hub',
        'pin', 'label', 'value', 'unit', 'status'}


def nearest(a, b):
    """Project the origin onto the closed segment [a, b]."""
    x, y = a
    dx, dy = b[0] - x, b[1] - y
    f = max(0, min(1, -(x * dx + y * dy) / (dx * dx + dy * dy or 1)))
    return math.hypot(x + f * dx, y + f * dy)


def assert_exterior(parts, width, half=136):
    outer = 105 + width / 2
    for cmd in parts:
        role = cmd['role']
        if role in DIAL:
            continue
        assert role in SNOW, role
        assert 0 <= cmd['opacity'] <= 1
        if cmd['kind'] == 'lines':
            dist = min(nearest(a, b) for line in cmd['lines'] for a, b in zip(line, line[1:])) - cmd['width'] / 2
            assert all(abs(x) + cmd['width'] / 2 < half and abs(y) + cmd['width'] / 2 < 136
                       for line in cmd['lines'] for x, y in line)
        elif cmd['kind'] == 'polygon':
            pts = cmd['points']
            pad = (cmd.get('width') or 0) / 2
            dist = min(nearest(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))) - pad
            assert all(abs(x) + pad < half and abs(y) + pad < 136 for x, y in pts)
        elif cmd['kind'] == 'circle':
            dist = math.hypot(cmd['x'], cmd['y']) - cmd['r']
            assert abs(cmd['x']) + cmd['r'] < half and abs(cmd['y']) + cmd['r'] < 136
        else:
            assert cmd['kind'] == 'arc' and role == 'shade'
            dist = cmd['r'] - cmd['width'] / 2
        assert dist >= outer - 1e-7, (role, dist, outer, cmd)


def test_snow_motion_envelopes():
    """Exercise web/snow.js across widths, intensities, seasons, fractions and empty states."""
    code = """
    global.window=global;
    require('./web/rain.js');
    require('./web/snow.js');
    require('./web/instruments.js');
    const data={styles:require('./instrument-design.json'),variants:{}};
    const rad=Math.PI/180;
    for(const speed of [false,true]) for(const width of [3,14,20])
    for(const level of ['light','moderate','heavy']) {
      const start=(speed?160:140)*rad, sweep=(speed?220:260)*rad;
      const side=speed?'speed':'context';
      const presets=['spring','summer','autumn','winter'].map(season=>
        BenchInstruments.resolve(data,'snowy','c',{width},{},level,season));
      for(let i=0;i<90;i++) {
        const instrument=presets[i%4], p=instrument.style[side];
        const fraction=i<2?0:Math.min(1,(i-1)/70);
        const dial={speed,available:i!==0,start,sweep,end:start+sweep*fraction,
          theme:{instrument,warning:'#983a10',faint:'#47637a'},weather:'snowy',
          rainHalfWidth:[136,184,280,375][i%4],motionTime:i/15,scale:1,warning:!speed&&fraction>=.8};
        const scene=BenchInstruments.compose(dial);
        if(i===0 && JSON.stringify(scene)!==JSON.stringify(BenchInstruments.compose(dial)))
          throw Error('non-deterministic snow');
        console.log(JSON.stringify([dial.rainHalfWidth,width,fraction,p.card.color,scene]));
      }
    }
    """
    output = subprocess.check_output(['node', '-e', code], cwd=HERE, encoding='utf8')
    frames = output.splitlines()
    assert len(frames) == 1620
    seen = set()
    for frame in frames:
        half, width, fraction, bg, parts = json.loads(frame)
        assert_exterior(parts, width, half)
        for cmd in parts:
            role = cmd['role']
            if role in SNOW:
                seen.add(role)
            if cmd['kind'] == 'text':
                assert not cmd.get('halo')
                assert _contrast(cmd['fill'], bg) >= 4.5
            if not fraction:
                assert role in {'track', 'rim', 'major', 'minor', 'value', 'unit', 'status', 'label', 'flake'}
    assert seen == SNOW


XMAS = SNOW | {
    'christmas-tree', 'christmas-dew', 'christmas-holly',
    'christmas-flake', 'christmas-gift', 'christmas-star', 'christmas-bauble',
}


def test_snow_christmas_envelopes_and_contrast():
    """Verify Christmas dress-up geometry stays strictly exterior across all seasons, levels & widths."""
    code = """
    global.window=global;
    require('./web/rain.js');
    require('./web/snow.js');
    require('./web/instruments.js');
    const data={styles:require('./instrument-design.json'),variants:{}};
    const rad=Math.PI/180;
    for(const speed of [false,true]) for(const width of [3,14,20])
    for(const level of ['light','moderate','heavy']) {
      const start=(speed?160:140)*rad, sweep=(speed?220:260)*rad;
      const side=speed?'speed':'context';
      const presets=['spring','summer','autumn','winter'].map(season=>
        BenchInstruments.resolve(data,'snowy','c',{width},{},level,season,true));
      for(let i=0;i<60;i++) {
        const instrument=presets[i%4], p=instrument.style[side];
        const fraction=i<2?0:Math.min(1,(i-1)/45);
        const dial={speed,available:i!==0,start,sweep,end:start+sweep*fraction,
          theme:{instrument,warning:'#b52f24',faint:'#5a7467'},weather:'snowy',
          rainHalfWidth:[136,184,280,375][i%4],motionTime:i/12,scale:1,warning:!speed&&fraction>=.8};
        const scene=BenchInstruments.compose(dial).map(it=>it.kind==='custom'?{...it,draw:undefined}:it);
        if(i===0 && JSON.stringify(scene)!==JSON.stringify(
          BenchInstruments.compose(dial).map(it=>it.kind==='custom'?{...it,draw:undefined}:it)))
          throw Error('non-deterministic christmas snow');
        console.log(JSON.stringify([dial.rainHalfWidth,width,fraction,p.card.color,scene]));
      }
    }
    """
    output = subprocess.check_output(['node', '-e', code], cwd=HERE, encoding='utf8')
    frames = output.splitlines()
    assert len(frames) == 1080
    seen = set()
    for frame in frames:
        half, width, fraction, bg, parts = json.loads(frame)
        outer = 105 + width / 2
        for cmd in parts:
            role = cmd['role']
            if role in DIAL:
                if cmd['kind'] == 'text':
                    assert _contrast(cmd['fill'], bg) >= 4.5
                continue
            assert role in XMAS, role
            seen.add(role)
            assert 0 <= cmd['opacity'] <= 1
            if cmd['kind'] == 'custom':
                dist = math.hypot(cmd['x'], cmd['y']) - cmd['r']
                assert dist >= outer - 1e-7, (role, dist, outer, cmd)
            elif cmd['kind'] == 'circle':
                dist = math.hypot(cmd['x'], cmd['y']) - cmd['r']
                assert dist >= outer - 1e-7
            elif cmd['kind'] == 'polygon':
                pts = cmd['points']
                pad = (cmd.get('width') or 0) / 2
                dist = min(nearest(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))) - pad
                assert dist >= outer - 1e-7
            elif cmd['kind'] == 'lines':
                dist = min(nearest(a, b) for line in cmd['lines'] for a, b in zip(line, line[1:])) - cmd['width'] / 2
                assert dist >= outer - 1e-7
            elif cmd['kind'] == 'arc':
                assert cmd['r'] - cmd['width'] / 2 >= outer - 1e-7
            if not fraction:
                assert role == 'flake'
    assert {'christmas-tree', 'christmas-holly', 'christmas-flake', 'christmas-gift',
            'christmas-star', 'christmas-bauble', 'christmas-dew'}.issubset(seen)


def test_snow_christmas_preference_defaults_and_toggle(tmp_path):
    from fastapi.testclient import TestClient
    from backend_server import BenchBackendState, create_app
    from run_demo import read_snow_christmas

    pref = tmp_path / 'appearance.json'
    assert read_snow_christmas(pref) is True
    state = BenchBackendState(initial_weather='snowy', initial_season='winter',
                              auto_weather=False, allow_geo_sync=False, is_capture=True)
    try:
        state.preference = pref
        state.auto_weather = True
        with TestClient(create_app(state)) as c:
            boot = c.get('/api/bootstrap').json()
            assert boot['snowChristmas'] is True
            for bad in ('yes', 1, None, [], {}):
                assert c.post('/api/theme', json={'snowChristmas': bad}).status_code == 422
            assert c.post('/api/theme', json={'snowChristmas': False, 'weather': 'snowy'}).status_code == 422
            res = c.post('/api/theme', json={'snowChristmas': False})
            assert res.status_code == 200 and res.json() == {'snowChristmas': False, 'autoWeather': True}
            assert c.get('/api/bootstrap').json()['snowChristmas'] is False
            assert read_snow_christmas(pref) is False
            res2 = c.post('/api/theme', json={'snowChristmas': True})
            assert res2.status_code == 200 and res2.json() == {'snowChristmas': True, 'autoWeather': True}
            assert read_snow_christmas(pref) is True
    finally:
        state.stop()
