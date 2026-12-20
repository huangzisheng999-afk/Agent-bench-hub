"""Unit tests for Snowy gauges: particle state machine, collision, gravity heightfield, SVG endpoint, and Penpot."""
import json
from math import cos, hypot, sin, radians
from pathlib import Path
import tkinter as tk
from zipfile import ZipFile

from PIL import ImageChops
import pytest

from ui_precision import Dial
import ui_snowy as snowy
import ui_theme as T
from ui_vector import polar
from ui_weather_palette import SEASON_META, SEASON_ORDER


def _dial(*, value=81.2, ring=False, dpi=1, reduced=False, color=None, seed=101):
    d = Dial(None, None, weather=snowy.SNOWY, reduced_motion=reduced)
    d._snow_seed = seed
    d.configure(round(272 * dpi), mode='ring' if ring else 'dial',
                color=color, maximum=1.0 if ring else 200.0, detail_scale=dpi)
    d.set_value(value, available=value is not None)
    d._build_base()
    return d


def _luminance(hex_color):
    hex_color = hex_color.lstrip('#')
    rgb = [int(hex_color[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(fg, bg):
    l1, l2 = _luminance(fg), _luminance(bg)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_snowy_svg_asset_hexagonal_symmetry_and_palette():
    assert snowy.SNOWY_SVG_PATH.is_file()
    spec = snowy.SNOWY_SVG_SPEC
    assert spec['viewbox'] == 128.0
    assert spec['outline']['stroke'].upper() == snowy.SNOW_FROST_BLUE
    assert spec['arms']['stroke_grad']['stops'][0][1].upper() == snowy.SNOW_WHITE
    assert spec['arms']['stroke_grad']['stops'][-1][1].upper() == snowy.SNOW_ICE_LIGHT
    assert len(snowy.parse_svg_subpaths(spec['arms']['d'])) == 18  # 6 arms + 12 chevron branches
    core_subs = snowy.parse_svg_subpaths(spec['core']['d'])
    assert len(core_subs) == 1 and len(core_subs[0][0]) == 6 and core_subs[0][1] is True

    # Rotated endpoint sprite preserves exact square sizing
    t0 = snowy.snowflake_tile(24, 0.0)
    t1 = snowy.snowflake_tile(24, 6.5)
    assert t0.size == t1.size == (24, 24)
    assert ImageChops.difference(t0, t1).getbbox()


def test_snow_particle_state_machine_and_collision_no_tunneling():
    state = snowy.create_snow_state(start=200.0, sweep=-220.0, seed=101, warm_up=False)
    assert 18 <= state['active_budget'] <= 35

    # Direct hit on upward-facing active progress bar (90 deg, u=0.5 <= active_frac=0.8) enters SETTLING
    state['active_frac'] = 0.80
    slot = state['pool'][0]
    ang = 90.0
    _, h_top, _ = snowy._node_at_angle(state, ang)
    r_surf = snowy.SNOW_REF_RADIUS + snowy.SNOW_OUTER_OVERHANG * 0.6 + h_top * 0.72
    slot['state'] = snowy.STATE_FALLING
    slot['layer'] = 'near'
    slot['no_collide_t'] = 0.0
    slot['prev_x'], slot['prev_y'] = polar(0.0, 0.0, r_surf + 1.2, ang)
    slot['x'], slot['y'] = polar(0.0, 0.0, r_surf - 0.5, ang)
    slot['vx'], slot['vy'] = 0.0, 14.0
    assert snowy._check_arc_collision(slot, state) is True
    assert slot['state'] in (snowy.STATE_SETTLING, snowy.STATE_SLIDING)
    assert hypot(slot['x'], slot['y']) == pytest.approx(r_surf, abs=0.25)

    # Empty inactive track (e.g. ang=60 deg when active_frac=0.40 -> u=0.636 > active_frac) NEVER accumulates snow
    slot_empty = state['pool'][2]
    state['active_frac'] = 0.40
    ang_empty = 60.0
    slot_empty['state'] = snowy.STATE_FALLING
    slot_empty['layer'] = 'near'
    slot_empty['no_collide_t'] = 0.0
    slot_empty['prev_x'], slot_empty['prev_y'] = polar(0.0, 0.0, snowy.SNOW_REF_RADIUS + 1.0, ang_empty)
    slot_empty['x'], slot_empty['y'] = polar(0.0, 0.0, snowy.SNOW_REF_RADIUS - 0.4, ang_empty)
    slot_empty['vx'], slot_empty['vy'] = 0.0, 14.0
    assert snowy._check_arc_collision(slot_empty, state) is False
    assert slot_empty['state'] == snowy.STATE_FALLING
    assert slot_empty['no_collide_t'] > 0.5

    # Vertical/downward-facing lower surface (192 deg) NEVER sticks; deflects outward with cooldown
    slot2 = state['pool'][1]
    ang_low = 192.0
    _, h_low, cap_low = snowy._node_at_angle(state, ang_low)
    assert cap_low == 0.0 and h_low == 0.0
    slot2['state'] = snowy.STATE_FALLING
    slot2['layer'] = 'near'
    slot2['no_collide_t'] = 0.0
    slot2['prev_x'], slot2['prev_y'] = polar(0.0, 0.0, snowy.SNOW_REF_RADIUS + 1.0, ang_low)
    slot2['x'], slot2['y'] = polar(0.0, 0.0, snowy.SNOW_REF_RADIUS - 0.3, ang_low)
    slot2['vx'], slot2['vy'] = 6.0, 16.0
    assert snowy._check_arc_collision(slot2, state) is False
    assert slot2['state'] == snowy.STATE_FALLING
    assert slot2['no_collide_t'] > 0.5
    assert hypot(slot2['x'], slot2['y']) > snowy.SNOW_REF_RADIUS

    # Falling snow particles are snow crystals (slightly larger than tiny dots)
    fresh = snowy.create_snow_state(start=200.0, sweep=-220.0, seed=101, warm_up=False)
    assert all(p['kind'] == 'crystal' for p in fresh['pool'] if p['state'] == snowy.STATE_FALLING)
    near_crystals = [p for p in fresh['pool'] if p['state'] == snowy.STATE_FALLING and p['layer'] == 'near']
    assert near_crystals and all(p['size'] >= 5.5 for p in near_crystals)


def test_snow_gravity_distribution_and_long_run_equilibrium():
    state = snowy.create_snow_state(start=200.0, sweep=-220.0, seed=101, warm_up=True)
    state['active_frac'] = 0.85
    # Run 200 simulated seconds (6000 steps) observing heightfield bounds and slides
    seen_states = set()
    max_observed_h = 0.0
    for step in range(6000):
        snowy._advance_physics_substep(state, 1.0 / 30.0)
        max_observed_h = max(max_observed_h, max(state['h']))
        for p in state['pool']:
            seen_states.add(p['state'])

    # Long-run thickness strictly respects 15%..40% cap of stroke width
    max_ratio = max_observed_h / snowy.SNOW_REF_STROKE
    assert snowy.SNOW_MIN_THICK_RATIO <= max_ratio <= snowy.SNOW_MAX_THICK_RATIO
    assert snowy.STATE_FALLING in seen_states
    assert snowy.STATE_SLIDING in seen_states
    assert snowy.STATE_DETACHED in seen_states

    # Gravity distribution: top > upper shoulder > lower rim == 0
    _, h_apex, _ = snowy._node_at_angle(state, 90.0)
    _, h_shoulder, _ = snowy._node_at_angle(state, 145.0)
    _, h_lower, _ = snowy._node_at_angle(state, 192.0)
    assert h_apex > h_shoulder > h_lower == 0.0


def test_snow_data_separation_and_independent_dual_gauges():
    d_spd = _dial(value=81.2, ring=False, seed=101)
    d_ctx = _dial(value=0.184, ring=True, seed=207)
    d_spd._motion_visible = lambda: True
    d_ctx._motion_visible = lambda: True
    d_spd._paint = lambda: None
    d_ctx._paint = lambda: None

    assert d_spd.frame(now=10.0)
    assert d_ctx.frame(now=10.0)
    st_spd = d_spd._snow_state
    st_ctx = d_ctx._snow_state
    assert st_spd is not st_ctx
    assert st_spd['pool'][0]['x'] != st_ctx['pool'][0]['x']

    # Rapid data updates + size resize MUST NOT reset snow accumulation or particle state
    snap_h = list(st_spd['h'])
    snap_x = st_spd['pool'][0]['x']
    d_spd.set_value(164.0, True)
    d_spd.set_value(32.0, True)
    d_spd.configure(300, mode='dial', maximum=200.0, detail_scale=1.0)
    assert d_spd._snow_state is st_spd
    assert d_spd._snow_state['h'] == snap_h
    assert d_spd._snow_state['pool'][0]['x'] == snap_x


@pytest.mark.parametrize('dpi', (1, 1.25, 1.5, 2))
def test_snowy_rendering_layers_and_states_across_dpi(dpi):
    prev_season = T.ACTIVE_SEASON
    prev_weather = T.ACTIVE_WEATHER
    try:
        T.apply_weather_palette(snowy.SNOWY, season='spring')

        d_spd = _dial(value=81.2, ring=False, dpi=dpi, seed=101)
        bmp0 = d_spd._bitmap()
        radius, stroke = d_spd._geometry(d_spd.size)
        cx = cy = d_spd.size / 2.0
        track_r = radius - stroke / 2.0

        # Speed dial at 40.6% (81.2/200): snow hugs ONLY the outer rim of active progress (140 deg & 195 deg),
        # while the inner ~75% of the active progress bar stays original seasonal hue and empty track stays clean
        px_prog_snow = bmp0.getpixel((round(cx + (track_r + 1.4 * dpi) * -0.766),
                                      round(cy - (track_r + 1.4 * dpi) * 0.643)))
        assert min(px_prog_snow) >= 205
        px_outer_start = bmp0.getpixel((round(cx + track_r * cos(radians(190.0))),
                                        round(cy - track_r * sin(radians(190.0)))))
        assert min(px_outer_start) >= 205
        px_inner_bar = bmp0.getpixel((round(cx + (track_r - stroke * 0.65) * -0.766),
                                      round(cy - (track_r - stroke * 0.65) * 0.643)))
        assert min(px_inner_bar) < 160 and px_inner_bar[1] > px_inner_bar[0]
        card_rgb = tuple(int(T.MONITOR['panel'][i:i + 2], 16) for i in (1, 3, 5))
        px_empty_top = bmp0.getpixel((round(cx), round(cy - (track_r + 3.0 * dpi))))
        assert max(abs(px_empty_top[c] - card_rgb[c]) for c in range(3)) <= 12

        # Ticks at inner radius remain crisp and uncovered by snow accumulation
        tick_r = track_r - stroke / 2.0 - 7.5 * dpi
        tx, ty = polar(cx, cy, tick_r, 90.0)
        px_tick = bmp0.getpixel((round(tx), round(ty)))
        assert px_tick != px_prog_snow

        # Advance simulation -> visible animation delta across frames
        d_spd._motion_visible = lambda: True
        d_spd._paint = lambda: None
        d_spd.frame(now=10.0)
        d_spd.frame(now=10.05)
        bmp1 = d_spd._bitmap()
        assert ImageChops.difference(bmp0, bmp1).getbbox()

        # Context ring warning >= 80% retains warning arc across main inner body & exposed tip + snow along outer rim
        d_warn = _dial(value=0.88, ring=True, dpi=dpi, color=T.MONITOR['warning'], seed=207)
        bmp_warn = d_warn._bitmap()
        mid_r = track_r - stroke * 0.58
        for u_chk in (0.52, 0.865):
            wx, wy = polar(cx, cy, mid_r, d_warn.start + d_warn.sweep * u_chk)
            w_patch = bmp_warn.crop((round(wx - 2 * dpi), round(wy - 2 * dpi),
                                     round(wx + 2 * dpi), round(wy + 2 * dpi)))
            assert any(r > b + 60 for r, g, b in w_patch.get_flattened_data())
        sx_out, sy_out = polar(cx, cy, track_r + 1.2 * dpi, d_warn.start + d_warn.sweep * 0.52)
        assert min(bmp_warn.getpixel((round(sx_out), round(sy_out)))) >= 205

        # Missing state renders clean frosted track without endpoint or particles
        d_miss = _dial(value=None, ring=False, dpi=dpi)
        assert not ImageChops.difference(d_miss._base.reduce(d_miss.ss), d_miss._bitmap()).getbbox()
    finally:
        T.apply_weather_palette(prev_weather, season=prev_season)


def test_snowy_visibility_pause_reduced_motion_and_seasons_wcag():
    d = _dial(value=81.2, ring=False)
    d._motion_visible = lambda: True
    d._paint = lambda: None
    assert d.frame(now=10.0)
    assert d.frame(now=10.10)
    el = d._snow_phase
    assert el > 0.0

    d._motion_visible = lambda: False
    assert not d.frame(now=15.0)
    assert d._snow_phase == el

    d._reduced_motion = True
    d._motion_visible = lambda: True
    assert not d.frame(now=15.1)
    assert d._snow_phase == el

    prev_season = T.ACTIVE_SEASON
    prev_weather = T.ACTIVE_WEATHER
    try:
        canvases = set()
        accents = set()
        for season in SEASON_ORDER:
            base = T.apply_weather_palette(snowy.SNOWY, season=season)
            canvases.add(base['canvas'])
            accents.add(T.MONITOR['accent'])
            assert _contrast(T.GAUGE['value'], base['surface']) >= 7.0
            assert _contrast(SEASON_META[season]['snowy_monitor']['gauge_primary'], base['surface']) >= 4.5
            assert _contrast(T.INK, base['canvas']) >= 4.5
            assert _contrast(T.MUTED, base['surface']) >= 4.5
            assert _contrast(T.FAINT, base['surface']) >= 4.5
        assert len(canvases) == 4 and len(accents) == 4
    finally:
        T.apply_weather_palette(prev_weather, season=prev_season)


def test_snowy_penpot_native_layers_and_no_media():
    pkg = Path(__file__).resolve().parent / 'fixtures' / 'bench-snowy-gauges.penpot'
    assert pkg.is_file()
    with ZipFile(pkg) as z:
        assert not any('/media/' in n or n.endswith(('.png', '.gif')) for n in z.namelist())
        objects = [json.loads(z.read(n)) for n in z.namelist()
                   if '/pages/' in n and len(n.split('/')) == 5]

    names = {o.get('name', ''): o for o in objects}
    for required in (
        '速度 · 微霜底轨',
        '速度 · 底轨外侧微霜白边',
        '速度 · 季节×冰蓝进度弧',
        '速度 · 积雪 · 接触阴影层 0',
        '速度 · 积雪 · 主体雪层 0',
        '速度 · 雪花端点 · 冰霜蓝轮廓',
        '速度 · 雪花端点 · 冰晶六臂',
        '速度 · 雪花端点 · 六角冰核',
        '上下文 · 微霜底轨',
        '上下文 · 季节×冰蓝进度弧',
        '上下文 · 积雪 · 主体雪层 0',
        '上下文 · 雪花端点 · 冰晶六臂',
        '速度 · 数据读数 · 原生高对比字体',
        '上下文 · 数据读数 · 原生高对比字体',
    ):
        assert required in names, f'Missing Penpot layer: {required}'

    for sname in ('速度 · 雪花端点 · 冰晶六臂', '上下文 · 雪花端点 · 冰晶六臂'):
        sobj = names[sname]
        assert sobj.get('proportionLock') is True
        assert 'strokeColorGradient' in sobj['strokes'][0]
