"""Unit tests for the Rainy dashboard gauges: colored water bottle, 1/8 water level, <20 zero cutoff, and drizzle animation."""
from PIL import ImageChops
import pytest

import ui_rainy as rainy
from ui_precision import Dial
import ui_theme as T
from ui_vector import blend, polar


def _dial(*, value=81.2, ring=False, dpi=1, reduced=False):
    d = Dial(None, None, weather=rainy.RAINY, reduced_motion=reduced)
    d.configure(round(272 * dpi), mode='ring' if ring else 'dial',
                maximum=1.0 if ring else 200.0, detail_scale=dpi)
    d.set_value(value, available=value is not None)
    d._build_base()
    return d


def test_rainy_water_fraction_rule():
    assert rainy.RAIN_WATER_SHARE == 1.0 / 8.0
    assert rainy.RAIN_WATER_MIN == 1.0 / 20.0
    assert rainy.rainy_water_fraction(0.0) == 0.0
    # Tiny non-zero progress clamps to current progress so water never overflows the bottle
    assert rainy.rainy_water_fraction(0.03) == pytest.approx(0.03)
    # Between 1/20 (5%) and 40%, current/8 < 1/20 -> floor at 1/20 (5%) of max scale
    for f in (0.05, 0.10, 0.184, 0.25, 0.40):
        assert rainy.rainy_water_fraction(f) == pytest.approx(1.0 / 20.0)
    # Above 40%, water level is exactly 1/8 of current progress bar
    for f in (0.406, 0.64, 0.88, 1.0):
        assert rainy.rainy_water_fraction(f) == pytest.approx(f / 8.0)


@pytest.mark.parametrize('dpi', (1, 1.25, 1.5, 2))
def test_rainy_bottle_water_and_zero_cutoff_across_dpi(dpi):
    prev_season = T.ACTIVE_SEASON
    prev_weather = T.ACTIVE_WEATHER
    try:
        T.apply_weather_palette(rainy.RAINY, season='spring')

        # 1. Speed dial (81.2 / 200 = 40.6% -> water = 5.075%) + upper merged gravity droplets
        d_high = _dial(value=81.2, ring=False, dpi=dpi)
        bmp_high_0 = d_high._bitmap()
        d_high._rain_phase = 54
        bmp_high_1 = d_high._bitmap()
        # Animation frames visibly move raindrops, waves & clouds
        assert ImageChops.difference(bmp_high_0, bmp_high_1).getbbox()

        radius, stroke = d_high._geometry(d_high.size)
        mid_r = (radius - stroke / 2.0) - stroke / 2.0
        # Sample inside lower water pool (~1.8% fraction, safely below 5.075% sine wave)
        wx, wy = polar(d_high.size / 2, d_high.size / 2, mid_r,
                       d_high.start + d_high.sweep * 0.018)
        water_px = bmp_high_0.getpixel((round(wx), round(wy)))
        expected_water = blend(rainy.RAIN_WATER_TINT, d_high.color, 0.28)
        r_exp, g_exp, b_exp = (int(expected_water[i:i + 2], 16) for i in (1, 3, 5))
        assert max(abs(water_px[0] - r_exp), abs(water_px[1] - g_exp),
                   abs(water_px[2] - b_exp)) <= 12

        # Sample inside upper translucent glass bottle (~28% fraction, above water pool)
        gx, gy = polar(d_high.size / 2, d_high.size / 2, mid_r,
                       d_high.start + d_high.sweep * 0.28)
        glass_px = bmp_high_0.getpixel((round(gx), round(gy)))
        assert glass_px != water_px

        # 2. Context ring (18.4%) -> water level floors at 1/20 (5%) of max scale, upper cavity stays glass
        r_low = _dial(value=0.184, ring=True, dpi=dpi)
        bmp_low = r_low._bitmap()
        rl, sl = r_low._geometry(r_low.size)
        mid_rl = (rl - sl / 2.0) - sl / 2.0
        # Bottom ~1.8% is filled with rainwater (1/20 floor)
        lwx, lwy = polar(r_low.size / 2, r_low.size / 2, mid_rl,
                         r_low.start + r_low.sweep * 0.018)
        low_water_px = bmp_low.getpixel((round(lwx), round(lwy)))
        low_water_exp = blend(rainy.RAIN_WATER_TINT, r_low.color, 0.28)
        wr2, wg2, wb2 = (int(low_water_exp[i:i + 2], 16) for i in (1, 3, 5))
        assert max(abs(low_water_px[0] - wr2), abs(low_water_px[1] - wg2),
                   abs(low_water_px[2] - wb2)) <= 12

        # Upper bottle (~10..14%) stays translucent glass
        glass_exp = blend(r_low.palette['panel'], r_low.color, 0.46)
        gr, gg, gb = (int(glass_exp[i:i + 2], 16) for i in (1, 3, 5))
        glass_samples = []
        for f_probe in (0.10, 0.12, 0.14):
            lx, ly = polar(r_low.size / 2, r_low.size / 2, mid_rl,
                           r_low.start + r_low.sweep * f_probe)
            glass_samples.append(bmp_low.getpixel((round(lx), round(ly))))
        assert any(
            max(abs(px[0] - gr), abs(px[1] - gg), abs(px[2] - gb)) <= 8
            for px in glass_samples
        )

        # 3. Missing -> identical to reduced base track (no bottle, no cloud)
        d_miss = _dial(value=None, ring=False, dpi=dpi)
        assert not ImageChops.difference(
            d_miss._base.reduce(d_miss.ss), d_miss._bitmap()).getbbox()
    finally:
        T.apply_weather_palette(prev_weather, season=prev_season)


def test_rainy_cloud_motion_and_visibility_pause():
    d = _dial(value=81.2, ring=False)
    d._motion_visible = lambda: True
    d._paint = lambda: None
    assert d.frame(now=10.0)
    assert d.frame(now=10.12)
    assert d._rain_phase > 0
    phase = d._rain_phase

    # Offscreen or unfocused window pauses elapsed rain time cleanly
    d._motion_visible = lambda: False
    assert not d.frame(now=14.0)
    d._motion_visible = lambda: True
    assert d.frame(now=20.0)
    assert d._rain_phase == phase

    # Reduced motion halts rain clock
    d._reduced_motion = True
    assert not d.frame(now=20.2)
    assert d._rain_phase == phase


def test_elevated_cloud_anchor_and_svg_drop_entry_and_speed():
    assert rainy.RAIN_LOGO_ANCHOR == (64.0, 114.0)
    assert rainy.RAIN_SVG_DROP_DUR == 1.0
    assert rainy.RAIN_SVG_DROP_SPAN == 20.0
    assert rainy.RAIN_SVG_DROPS == ((52.0, 0.0), (64.0, 0.4), (76.0, 0.8))

    # Cloud bob period is 3s with cubic-bezier(.42, 0, .58, 1) ease-in-out
    assert abs(rainy.cloud_lifts(0)[1]) < 1e-6
    assert abs(rainy.cloud_lifts(round(rainy.RAIN_STEPS / 2))[1] + 3.0) < 1e-6

    # SVG raindrop trajectory reaches from just beneath cloud (y=87) into bottle cap
    # around eye-level anchor (y=114 -> drop span ends y=107..110, <= 114)
    scale_k = rainy.RAIN_LOGO_TILE / 128.0
    drops_mid = list(rainy.svg_drop_samples(54, ring=False))
    assert len(drops_mid) == 3
    for sx, sy0, sy1, alpha in drops_mid:
        assert sx in (52.0, 64.0, 76.0)
        assert 87.0 <= sy0 <= 107.0
        assert sy1 - sy0 == 3.0
        assert 0.0 < alpha <= 1.0
        # Mapped vertical position relative to bottle center ey falls inside bottle cap radius (~7.6 px)
        dy_from_ey = (sy1 - rainy.RAIN_LOGO_ANCHOR[1]) * scale_k
        assert -9.5 < dy_from_ey < 0.0

    # At 90-degree dial apex with maximum upward cloud bob (phase=90 -> -3 SVG units),
    # cloud renders cleanly inside canvas without top clipping across all DPI scales.
    for dpi in (1, 1.25, 1.5, 2):
        d_apex = _dial(value=100.0, ring=False, dpi=dpi)
        d_apex._rain_phase = 90
        diff = ImageChops.difference(d_apex._base.reduce(d_apex.ss), d_apex._bitmap()).getbbox()
        assert diff is not None
        assert diff[1] >= 2 * dpi


def test_bottle_stream_speed_matches_svg_raindrops():
    assert abs(rainy.RAIN_SVG_DROP_SPEED - 6.875) < 1e-6
    assert not hasattr(rainy, '_paint_splash_beads')

    d = _dial(value=81.2, ring=False, dpi=1)
    radius, stroke = d._geometry(d.size)
    mid_r = (radius - stroke / 2.0) - stroke / 2.0
    inner_stroke = stroke - 2.9
    r_in_wall, r_out_wall = rainy._wall_contact_radii(mid_r, inner_stroke)

    # 1. Token dial (81.2): all 3 SVG cloud drop lanes extend downward, hit INNER wall, and generate inner-wall stream
    tr_tok = rainy._trace_cloud_lane_hits(
        136.0, 136.0, mid_r, inner_stroke, d.start, d.sweep, 0.406,
        rainy.rainy_water_fraction(0.406), 1.0, 1.0)
    assert tr_tok is not None and tr_tok['wall_side'] == 'in'
    assert [ln[5] for ln in tr_tok['lanes']] == ['in', 'in', 'in']
    ext_tok0 = list(rainy._extend_drop_samples(tr_tok, 136.0, 0, 1.0, 1.0, ring=False))
    ext_tok_loop = list(rainy._extend_drop_samples(tr_tok, 136.0, rainy.RAIN_STEPS, 1.0, 1.0, ring=False))
    assert len(ext_tok0) >= 3
    for a, b in zip(ext_tok0, ext_tok_loop):
        assert a[0] == pytest.approx(b[0], abs=1e-5) and a[1] == pytest.approx(b[1], abs=1e-5)

    pts_tok0, rads_tok0 = rainy._wall_stream_geometry(
        136.0, 136.0, mid_r, inner_stroke, tr_tok, 0.0, 1.0, 1.0)
    pts_tok_loop, rads_tok_loop = rainy._wall_stream_geometry(
        136.0, 136.0, mid_r, inner_stroke, tr_tok, 1.0, 1.0, 1.0)
    mid_pt = pts_tok0[len(pts_tok0) // 2]
    mid_rad = rads_tok0[len(rads_tok0) // 2]
    r_mid = ((mid_pt[0] - 136.0) ** 2 + (mid_pt[1] - 136.0) ** 2) ** 0.5
    # Clings flush to the inner glass wall
    assert r_mid - mid_rad <= r_in_wall + 0.6
    for a, b in zip(pts_tok0, pts_tok_loop):
        assert a[0] == pytest.approx(b[0], abs=1e-5) and a[1] == pytest.approx(b[1], abs=1e-5)
    for ra, rb in zip(rads_tok0, rads_tok_loop):
        assert ra == pytest.approx(rb, abs=1e-5)

    # 2. Context ring (18.4%): 3 SVG cloud drop lanes fall vertically inside the glass cavity,
    # hit the OUTER wall progressively from left -> center -> right, and generate an outer-wall stream
    r_low = _dial(value=0.184, ring=True, dpi=1)
    rl, sl = r_low._geometry(r_low.size)
    mid_rl = (rl - sl / 2.0) - sl / 2.0
    _, r_out_ctx = rainy._wall_contact_radii(mid_rl, sl - 2.9)
    tr_ctx = rainy._trace_cloud_lane_hits(
        136.0, 136.0, mid_rl, sl - 2.9, r_low.start, r_low.sweep, 0.184,
        rainy.rainy_water_fraction(0.184), 1.0, 1.0)
    assert tr_ctx is not None and tr_ctx['wall_side'] == 'out'
    assert [ln[5] for ln in tr_ctx['lanes']] == ['out', 'out', 'out']
    # Left lane hits outer wall earliest, center next, right furthest down
    y_hits = [ln[4] for ln in tr_ctx['lanes']]
    assert y_hits[0] < y_hits[1] < y_hits[2]
    ext_ctx = list(rainy._extend_drop_samples(tr_ctx, 136.0, 54, 1.0, 1.0, ring=True))
    # Multiple staggered vertical raindrops across all 3 SVG lanes
    assert len({round(dp[0], 2) for dp in ext_ctx}) == 3
    assert len(ext_ctx) >= 9

    pts_ctx0, rads_ctx0 = rainy._wall_stream_geometry(
        136.0, 136.0, mid_rl, sl - 2.9, tr_ctx, 0.0, 1.0, 1.0)
    # Stream grows thicker as all 3 lanes join along the outer wall
    assert rads_ctx0[-1] > rads_ctx0[0]
    bot_pt = pts_ctx0[-3]
    bot_rad = rads_ctx0[-3]
    r_bot = ((bot_pt[0] - 136.0) ** 2 + (bot_pt[1] - 136.0) ** 2) ** 0.5
    assert r_bot + bot_rad >= r_out_ctx - 0.6

    # Continuous sub-segment flow sheen (no discrete stepping)
    sub_a, _ = rainy._resample_subpath(pts_ctx0, rads_ctx0, 0.10, 0.36, steps=10)
    sub_b, _ = rainy._resample_subpath(pts_ctx0, rads_ctx0, 0.11, 0.37, steps=10)
    assert len(sub_a) == 10 and sub_a[0] != sub_b[0]

    # 3. Cloud movement upper limit stays parked at minor tick 21/44 (1 minor tick left of 90-deg apex)
    # even when progress advances to 50%, 88%, or 100%, keeping full continuous inner-wall flow.
    assert rainy.RAIN_CLOUD_MAX_FRACTION == pytest.approx(21.0 / 44.0)
    tr_max = rainy._trace_cloud_lane_hits(
        136.0, 136.0, mid_rl, sl - 2.9, r_low.start, r_low.sweep, 1.0,
        rainy.rainy_water_fraction(1.0), 1.0, 1.0)
    tr_cap = rainy._trace_cloud_lane_hits(
        136.0, 136.0, mid_rl, sl - 2.9, r_low.start, r_low.sweep, rainy.RAIN_CLOUD_MAX_FRACTION,
        rainy.rainy_water_fraction(1.0), 1.0, 1.0)
    assert tr_max is not None and tr_cap is not None
    assert tr_max['ex'] == pytest.approx(tr_cap['ex'])
    assert tr_max['ey'] == pytest.approx(tr_cap['ey'])
    assert tr_max['wall_side'] == 'in' and tr_max['descends'] is True
    assert tr_max['ey'] < 136.0 and tr_max['ex'] < 136.0
    stream_max = rainy._wall_stream_geometry(
        136.0, 136.0, mid_rl, sl - 2.9, tr_max, 0.3, 1.0, 1.0)
    assert stream_max is not None and len(stream_max[0]) == 32

    # 3b. Glass bottle also caps with rain cloud at 21/44 while 1/8 water pool still grows to 12.5%
    d_full = _dial(value=200.0, ring=False, dpi=1)
    bmp_full = d_full._bitmap()
    rf_d, sf_d = d_full._geometry(d_full.size)
    mid_full = (rf_d - sf_d / 2.0) - sf_d / 2.0
    # Sample inside 1/8 water pool (at 0.09 < 0.125), inside capped upper glass (0.43 < 21/44),
    # and beyond cap on empty dial track (0.72 > 21/44)
    w_pt = polar(d_full.size / 2, d_full.size / 2, mid_full, d_full.start + d_full.sweep * 0.09)
    g_pt = polar(d_full.size / 2, d_full.size / 2, mid_full, d_full.start + d_full.sweep * 0.43)
    t_pt = polar(d_full.size / 2, d_full.size / 2, mid_full, d_full.start + d_full.sweep * 0.72)
    px_w = bmp_full.getpixel((round(w_pt[0]), round(w_pt[1])))
    px_g = bmp_full.getpixel((round(g_pt[0]), round(g_pt[1])))
    px_t = bmp_full.getpixel((round(t_pt[0]), round(t_pt[1])))
    track_rgb = tuple(int(T.GAUGE['track'][i:i + 2], 16) for i in (1, 3, 5))
    assert px_w != px_g
    assert max(abs(px_t[0] - track_rgb[0]), abs(px_t[1] - track_rgb[1]),
               abs(px_t[2] - track_rgb[2])) <= 3
    assert max(abs(px_g[0] - track_rgb[0]), abs(px_g[1] - track_rgb[1]),
               abs(px_g[2] - track_rgb[2])) >= 12

    # 4. Original dual-layer counter-phase sine waves & gently rising pool micro-bubbles
    wb0, wf0 = rainy._sine_wave_points(136.0, 136.0, mid_r - 5.5, mid_r + 5.5, 207.0, d.sweep, 0.0, 1.0, 1.0)
    wb1, wf1 = rainy._sine_wave_points(136.0, 136.0, mid_r - 5.5, mid_r + 5.5, 207.0, d.sweep, 0.25, 1.0, 1.0)
    assert len(wb0) == 15 and len(wf0) == 15
    assert wb0 != wb1 and wf0 != wf1
    assert len(rainy._POOL_BUBBLE_SPECS) >= 3


def test_rainy_scheme_a_overcast_palette_across_four_seasons():
    prev_season = T.ACTIVE_SEASON
    prev_weather = T.ACTIVE_WEATHER
    expected = {
        'spring': ('#e4eae6', '#f1f5f2', '#d7e0da', '#587866'),
        'summer': ('#e0e9ea', '#eef4f5', '#d1dfe1', '#43737a'),
        'autumn': ('#eae5df', '#f5f2ee', '#ded7ce', '#856248'),
        'winter': ('#e2e7ee', '#eff3f7', '#d4dce6', '#576d85'),
    }
    try:
        for season, (canvas, surface, sidebar, gauge_primary) in expected.items():
            base = T.apply_weather_palette(rainy.RAINY, season=season)
            assert base['canvas'] == canvas
            assert base['surface'] == surface
            assert base['sidebar'] == sidebar
            assert T.MONITOR['gauge_primary'] == gauge_primary
            # Switching back to cloudy restores season monitor gauge_primary cleanly
            cloudy_base = T.apply_weather_palette('cloudy', season=season)
            assert cloudy_base['canvas'] != canvas
            assert T.MONITOR['gauge_primary'] == T.SEASON_META[season]['monitor']['gauge_primary']
    finally:
        T.apply_weather_palette(prev_weather, season=prev_season)
