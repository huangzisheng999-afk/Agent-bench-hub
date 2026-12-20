import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile

import pytest
from PIL import ImageChops

from ui_demo_style import (BOARD_NAME, LAYER, LEGACY_WEATHER_ROLES, PAGE_NAME, ROLES,
                           SUNNY_ROLES, THEME_DEFAULTS, decode_layers, read_penpot)
import ui_demo_style
from ui_gauge_weather import (CLEAR_DAY, SUN_ACCENT, SUN_CORE_DEFAULTS,
                              SUN_PERIOD, SUN_STEPS, sun_tile)
from ui_precision import Dial
from ui_theme import GAUGE, MONITOR

ROOT = Path(__file__).resolve().parents[2]
# Prior editable export is a style-compatibility fixture, not this demo's geometry.
DESIGN = Path(__file__).parent / 'fixtures' / 'bench-editable-gauges.penpot'
LEGACY_SUNNY_DESIGN = DESIGN.with_name('bench-sunny-20s-no-peak.penpot')
SUNNY_DESIGN = ROOT / 'bench-ui-clarity.penpot'


def patch_design(dest):
    with ZipFile(DESIGN) as source, ZipFile(dest, 'w') as out:
        for file in source.infolist():
            data = source.read(file)
            if file.filename.endswith('.json') and '/pages/' in file.filename:
                shape = json.loads(data)
                for role, key, value in (
                    ('speed.progress', 'strokeColor', '#7047b2'),
                    ('speed.progress', 'strokeWidth', 11),
                    ('context.progress', 'strokeColor', '#287188'),
                ):
                    if shape.get('name', '').endswith(f'[bench.{role}]'):
                        shape['strokes'][0][key] = value
                if shape.get('name', '').endswith('[bench.speed.beam-inner]'):
                    shape['fills'][0].update(fillColor='#ee9041', fillOpacity=.28)
                if shape.get('name', '').endswith('[bench.speed.period]'):
                    shape['content']['children'][0]['children'][0]['children'][0]['text'] = '4.0'
                data = json.dumps(shape).encode()
            out.writestr(file.filename, data)
    return dest


def configured(side):
    d = Dial(None, None, weather=CLEAR_DAY)
    d.demo_side = side
    ring = side == 'context'
    d.configure(272, mode='ring' if ring else 'dial', maximum=1 if ring else 200)
    d.set_value(.184 if ring else 81.2)
    d._build_base()
    return d


def test_native_layers_and_connected_inputs():
    data = read_penpot(DESIGN)
    assert data['speed']['period'] == {'seconds': 6}
    assert all(data[side].keys() == roles for side, roles in ROLES.items())
    with ZipFile(DESIGN) as z:
        assert not any('/media/' in n or n.endswith(('.png', '.gif')) for n in z.namelist())
        assert any(json.loads(z.read(n)).get('name') == PAGE_NAME for n in z.namelist()
                   if len(n.split('/')) == 4 and '/pages/' in n)
        objects = [json.loads(z.read(n)) for n in z.namelist()
                   if len(n.split('/')) == 5 and '/pages/' in n]
    for hook in ('speed.progress', 'speed.sun-core', 'speed.sun-rays', 'speed.beam-inner'):
        select = [o for o in objects if o['name'].endswith(f'[bench.{hook}]')]
        assert len(select) == 1 and select[0]['type'] in ('path', 'circle')
    assert any(o['name'] == BOARD_NAME for o in objects)


def test_sunny_archive_preserves_beam_paths_and_has_no_peak_marker():
    style = read_penpot(SUNNY_DESIGN)
    assert all(style[side].keys() == roles for side, roles in SUNNY_ROLES.items())
    assert style['speed']['period'] == {'seconds': SUN_PERIOD}
    assert style['speed']['beam-inner'] == {'color': '#fbbf24', 'alpha': 68/255}
    assert style['speed']['beam-outer'] == {'color': '#fbbf24', 'alpha': 44/255}
    sun_rays = {}
    with ZipFile(SUNNY_DESIGN) as archive:
        assert not any('/media/' in n for n in archive.namelist())
        for entry in archive.namelist():
            if '/pages/' not in entry or len(entry.split('/')) != 5:
                continue
            shape = json.loads(archive.read(entry))
            assert '速度峰值标' not in shape['name']
            if '[bench.speed.beam-' in shape['name']:
                a, b, c, d, closing = [complex(s['params']['x'], s['params']['y'])
                                       for s in shape['content'][:-1]]
                assert closing == a
                assert shape['type'] == 'path' and abs((b-a) - (c-d)) < 1e-9
                grad = shape['fills'][0]['fillColorGradient']
                stops = sorted(grad['stops'], key=lambda s: s['offset'])
                assert grad['type'] == 'linear'
                assert [(s['offset'], s['opacity'], s['color'].lower()) for s in stops] == [
                    (0, 0, '#fbbf24'), (1, 1, '#fbbf24')]
            for side in ('speed', 'context'):
                if shape['name'].endswith(f'[bench.{side}.sun-rays]'):
                    sun_rays[side] = shape
    assert set(sun_rays) == {'speed', 'context'}
    # Context sun rays carry a 22.5 deg phase offset relative to speed sun rays.
    def center_offsets(shape):
        box = shape['selrect']
        cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        return [(round(s['params']['x'] - cx, 2), round(s['params']['y'] - cy, 2))
                for s in shape['content'] if 'x' in s.get('params', {})]
    assert center_offsets(sun_rays['speed']) != center_offsets(sun_rays['context'])


def test_restored_rim_is_a_native_neutral_stroke_below_progress():
    style = read_penpot(SUNNY_DESIGN)
    old_style = read_penpot(LEGACY_SUNNY_DESIGN)
    assert all(old_style[side].keys() == roles for side, roles in LEGACY_WEATHER_ROLES.items())
    with ZipFile(SUNNY_DESIGN) as archive:
        objects = [json.loads(archive.read(e)) for e in archive.namelist()
                   if '/pages/' in e and len(e.split('/')) == 5]
    shapes = {o['id']: o for o in objects}
    board = next(o for o in objects if o['name'] == BOARD_NAME)
    ordered = [shapes[id] for id in board['shapes']]
    for side in ('speed', 'context'):
        index, rim = next((i, o) for i, o in enumerate(ordered)
                          if o['name'].endswith(f'[bench.{side}.rim]'))
        assert rim['type'] == 'path' and not rim['fills']
        assert ordered[index-1]['name'].startswith('底轨')
        assert any(o['name'].endswith(f'[bench.{side}.progress]') for o in ordered[index+1:])
        assert rim['strokes'][0]['strokeWidth'] == 1
        assert rim['strokes'][0]['strokeCapStart'] == 'round'
        assert rim['strokes'][0]['strokeCapEnd'] == 'round'
        assert style[side]['rim']['color'] == GAUGE['track_rim'].lower() == '#f3f7f1'


def test_new_archive_contains_native_theme_layers_and_a_two_stop_progress():
    style = read_penpot(SUNNY_DESIGN)
    assert ui_demo_style.theme_values(style) == THEME_DEFAULTS
    with ZipFile(SUNNY_DESIGN) as z:
        objects = [json.loads(z.read(n)) for n in z.namelist()
                   if '/pages/' in n and len(n.split('/')) == 5]
    linked = {layer['name'].rsplit('[bench.', 1)[1][:-1]: layer
              for layer in objects if LAYER.search(layer['name'])}
    for key in THEME_DEFAULTS:
        layer = linked['theme.' + key]
        assert layer['type'] == ('path' if key == 'track' else 'rect')
    track_stroke = linked['theme.track']['strokes'][0]
    assert track_stroke['strokeCapStart'] == 'round'
    assert track_stroke['strokeCapEnd'] == 'round'
    for side in SUNNY_ROLES:
        arc = linked[side+'.progress']
        assert arc['type'] == 'path'
        stroke = arc['strokes'][0]
        assert 'strokeColor' not in stroke
        assert stroke['strokeCapStart'] == 'round'
        assert stroke['strokeCapEnd'] == 'round'
        assert stroke['strokeWidth'] == 14.0
        stops = stroke['strokeColorGradient']['stops']
        assert [stop['offset'] for stop in stops] == [0, 1]
        assert style[side]['progress']['color'] == MONITOR['gauge_primary'].lower()
        assert style[side]['progress']['tip'] == style[side]['sun-rays']['color'] == SUN_ACCENT
        # Orbiting sun sits cleanly outside the outer edge of the 14px progress track.
        sun_core = linked[side+'.sun-core']
        track_box = (linked['theme.track'] if side == 'speed'
                     else next(o for o in objects if o['name'] == '底轨 · 暖沙色'))['selrect']
        tcx = track_box['x'] + track_box['width'] / 2
        tcy = arc['selrect']['y'] + arc['selrect']['height'] / 2 if side == 'context' else None
        scx = sun_core['selrect']['x'] + sun_core['selrect']['width'] / 2
        scy = sun_core['selrect']['y'] + sun_core['selrect']['height'] / 2
        if side == 'speed':
            hub = next(o for o in objects if o['name'] == '⟷ 转轴 · 填充')['selrect']
            hcx, hcy = hub['x'] + hub['width'] / 2, hub['y'] + hub['height'] / 2
            assert ((scx - hcx) ** 2 + (scy - hcy) ** 2) ** 0.5 > track_box['width'] / 2
        else:
            assert scx < track_box['x']  # Context 18.4% orbits left of the left track edge.


def test_edited_gradient_drives_native_dial_without_recoloring_other_dial(monkeypatch, tmp_path):
    changed = tmp_path/'edited-gradient.penpot'
    with ZipFile(SUNNY_DESIGN) as src, ZipFile(changed, 'w') as dest:
        for entry in src.infolist():
            data = src.read(entry)
            if '/pages/' in entry.filename and len(entry.filename.split('/')) == 5:
                shape = json.loads(data)
                if shape['name'].endswith('[bench.speed.progress]'):
                    stroke = shape['strokes'][0]
                    stroke['strokeWidth'] = 10
                    stops = stroke['strokeColorGradient']['stops']
                    stops[0]['color'], stops[1]['color'] = '#264b88', '#b53f69'
                    data = json.dumps(shape).encode()
            dest.writestr(entry, data)
    monkeypatch.setattr(ui_demo_style, 'STYLE', read_penpot(SUNNY_DESIGN))
    speed, ring = configured('speed'), configured('context')
    before_speed, before_ring = speed._bitmap(), ring._bitmap()
    style = read_penpot(changed)
    assert ui_demo_style.validate_saved(style)['speed']['progress'] == {
        'color': '#264b88', 'tip': '#b53f69', 'width': 10}
    monkeypatch.setattr(ui_demo_style, 'STYLE', style)
    after = configured('speed')
    assert after._geometry(after.size)[1] == 10 and after.value == speed.value
    assert ImageChops.difference(before_speed, after._bitmap()).getbbox()
    assert not ImageChops.difference(before_ring, configured('context')._bitmap()).getbbox()


def test_imported_rim_stroke_changes_only_the_selected_dial(monkeypatch, tmp_path):
    changed = tmp_path/'edited.penpot'
    with ZipFile(SUNNY_DESIGN) as src, ZipFile(changed, 'w') as dest:
        for entry in src.infolist():
            data = src.read(entry)
            if '/pages/' in entry.filename and len(entry.filename.split('/')) == 5:
                shape = json.loads(data)
                if shape['name'].endswith('[bench.speed.rim]'):
                    shape['strokes'][0]['strokeColor'] = '#3859ff'
                    data = json.dumps(shape).encode()
            dest.writestr(entry, data)
    monkeypatch.setattr(ui_demo_style, 'STYLE', read_penpot(SUNNY_DESIGN))
    speed, context = (configured(side) for side in ('speed', 'context'))
    before_speed, before_context = speed._bitmap(), context._bitmap()
    monkeypatch.setattr(ui_demo_style, 'STYLE', read_penpot(changed))
    speed._build_base()
    context._build_base()
    assert ImageChops.difference(before_speed, speed._bitmap()).getbbox()
    assert not ImageChops.difference(before_context, context._bitmap()).getbbox()
    assert speed.value == 81.2 and context.value == .184


def test_edited_archive_changes_actual_dial_and_keeps_telemetry(monkeypatch, tmp_path):
    baseline = read_penpot(DESIGN)
    edited = read_penpot(patch_design(tmp_path/'edited.penpot'))
    monkeypatch.setattr(ui_demo_style, 'STYLE', baseline)
    before = configured('speed')
    img = before._bitmap()
    monkeypatch.setattr(ui_demo_style, 'STYLE', edited)
    after = configured('speed')
    assert after._geometry(after.size)[1] == 11
    assert before.value == after.value == 81.2 and before._shown == after._shown
    bmp = after._bitmap()
    assert ImageChops.difference(img, bmp).getbbox()
    assert bytes((112, 71, 178)) in bmp.tobytes()
    assert bytes((40, 113, 136)) in configured('context')._bitmap().tobytes()
    assert edited['speed']['beam-inner'] == {'color': '#ee9041', 'alpha': .28}


def test_edited_period_drives_shared_clock(monkeypatch, tmp_path):
    monkeypatch.setattr(ui_demo_style, 'STYLE', read_penpot(patch_design(tmp_path/'edited.penpot')))
    for side in ('speed', 'context'):
        d = configured(side)
        d._sun_visible = lambda: True
        for i in range(33):
            d._advance_sun(10+i*.125)
            if i == 16:
                assert d._sun_phase == (SUN_STEPS // 2 + d._sun_phase_offset) % SUN_STEPS
        assert d._sun_phase == d._sun_phase_offset


def test_alpha_color_and_bad_layer():
    assert sun_tile(64, 0, ('#3b84da', '#fbbf24', '#f8af18', '#f8af18')).tobytes() != (
        sun_tile(64, 0).tobytes())
    assert sun_tile(64, 0, (SUN_ACCENT, *SUN_CORE_DEFAULTS)).tobytes() == sun_tile(64, 0).tobytes()
    with pytest.raises(ValueError, match='缺少'):
        decode_layers([])
    with pytest.raises(ValueError, match='数值必须'):
        decode_layers([dict(name='[bench.speed.period]', characters='Infinity')])


def test_local_bridge_requires_explicit_authenticated_apply(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from demo_bridge import serve
    package = SUNNY_DESIGN
    with ZipFile(package) as z:
        objects = [json.loads(z.read(n)) for n in z.namelist()
                   if len(n.split('/')) == 5 and '/pages/' in n]
    linked = [o for o in objects if LAYER.search(o['name'])]
    assert len(linked) == sum(map(len, SUNNY_ROLES.values())) + len(THEME_DEFAULTS)
    local_open = build_opener(ProxyHandler({})).open
    server, queue = serve(0)
    origin = f'http://127.0.0.1:{server.server_port}'
    try:
        with local_open(origin+'/ui.html', timeout=2) as page:
            token = re.search(r'name="bench-token" content="([^"]+)', page.read().decode())[1]
        with local_open(origin+'/manifest.json', timeout=2) as manifest:
            assets = json.load(manifest)
        for asset in (assets['code'], assets['icon'], 'panel.js'):
            with local_open(origin+'/'+asset, timeout=2) as res:
                content = res.read()
                assert res.status == 200 and content
                if asset.endswith('.js'):
                    assert origin.encode() in content
        assert queue.empty()

        def apply(token_value, source=origin):
            req = Request(origin+'/apply', data=json.dumps(linked).encode(),
                          headers={'Origin': source, 'Content-Type': 'application/json',
                                   'X-Bench-Demo-Token': token_value})
            with local_open(req, timeout=4) as response:
                return json.load(response)

        for params in (('invalid',), (token, 'https://example.invalid')):
            with pytest.raises(HTTPError) as exc:
                apply(*params)
            assert exc.value.code == 403
        assert queue.empty()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(apply, token)
            design, done = queue.get(timeout=2)
            assert design == read_penpot(package)
            done.set_result('同步完成')
            assert pending.result(timeout=4) == {'message': '同步完成'}
    finally:
        server.shutdown()
        server.server_close()

