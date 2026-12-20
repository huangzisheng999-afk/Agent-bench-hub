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
ARCHIVE = HERE / 'bench-snowy-anime-minimal.penpot'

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


def test_snow_native_keyframes():
    scenes = json.loads((HERE / 'evidence/snow/scenes.json').read_text('utf8'))
    assert [r['intensity'] for r in scenes[:3]] == list(gw.RAIN_LEVELS)
    for side in (0, 1):
        counts = []
        for r in scenes:
            d = r['dials'][side]
            parts = d['scene']
            roles = [cmd['role'] for cmd in parts]
            counts.append((roles.count('flake'), sum(k in SNOW for k in roles)))
            assert {'value', 'status', 'unit'} <= set(roles)
            bg = next(o['fill'] for o in r['layers'] if o.get('mode') == d['side'])
            width = next(o['width'] for o in parts if o['role'] == 'track')
            half = round(d['w']) * 136 / d['width']
            assert_exterior(parts, width, half)
            if d['shown'] == 0:
                assert not {'needle', 'hub', 'progress', 'counterweight'}.intersection(roles)
                assert SNOW.intersection(roles) <= {'flake'}
                assert d['available'] == (r['target'] == 'zero')
            else:
                assert ('needle' in roles) == (not side)
                assert {'crystal', 'glint'} <= set(roles)
            for item in parts:
                if item['kind'] == 'text':
                    assert not item.get('halo')
                    assert _contrast(item['fill'], bg) >= 4.5
        for light, moderate, heavy in zip(*counts[:3]):
            assert light <= moderate <= heavy and light < heavy


def test_snow_penpot_roundtrip():
    assert read_focus(ARCHIVE.read_bytes()) == {'instruments': board_defaults(snow=True)}
    with ZipFile(ARCHIVE) as z:
        shapes = [json.loads(z.read(f)) for f in z.namelist() if f.count('/') == 4]
    assert not any(o['type'] == 'image' for o in shapes)
    assert sum(bool(TAG.search(o['name'])) for o in shapes) == 61


@pytest.mark.parametrize('param,value', [('gust', '-1'), ('gust', '33'), ('swell', '61'),
                                         ('delay', '801'), ('glint', '11'), ('glint', '61')])
def test_invalid_snow_flow_rejected(param, value):
    with ZipFile(ARCHIVE) as src:
        shapes = [json.loads(src.read(n)) for n in src.namelist() if n.count('/') == 4]
    match, = [o for o in shapes if o['name'].endswith('.flow.' + param + ']')]
    match['content']['children'][0]['children'][0]['children'][0]['text'] = value
    with pytest.raises(ValueError):
        read_instruments(shapes, snow=True)
