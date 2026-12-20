from math import cos, floor, hypot, isclose, radians, sin, sqrt
from unittest.mock import Mock, patch

from PIL import Image, ImageChops, ImageColor
import pytest

from ui_gauge_weather import (CLEAR_DAY, SUN_ACCENT, SUN_BLEND_RATIO,
                              SUN_BLEND_SWEEP, SUN_FPS, SUN_ORBIT_DIAMETER,
                              SUN_PERIOD, SUN_PHASE_OFFSET_RING, SUN_STEPS,
                              paint_clear_day, sun_endpoint, sun_tile,
                              transition_start)
from ui_precision import Dial
from ui_theme import GAUGE, TYPE_METRIC_EMPTY
from ui_vector import polar


def dial(mode='dial', scale=1, shown=None, weather=CLEAR_DAY, *,
         reduced_motion=False, color='#577249'):
    d = Dial(None, None, weather=weather, reduced_motion=reduced_motion)
    d.configure(round(272 * scale), mode=mode, color=color, detail_scale=scale)
    d.set_value(shown)
    d._build_base()
    return d


@pytest.mark.parametrize('mode', ['dial', 'ring'])
@pytest.mark.parametrize('scale', [1, 1.25, 1.5, 2])
def test_progress_has_round_caps_and_orbiting_sun(mode, scale):
    d = dial(mode, scale, .34)
    with (patch.object(d, '_arc', wraps=d._arc) as arc,
          patch('ui_precision.paint_clear_day') as sun):
        d._bitmap()
    assert arc.call_count == 2
    progress, fade = arc.call_args_list
    assert progress.kwargs['cap'] is True
    assert progress.kwargs['cap_end'] is True
    assert fade.kwargs['cap'] is False
    assert fade.kwargs['cap_end'] is True
    _, x, y, outer, start, end, width, _ = progress.args
    _, center, endpoint, stroke, _, _ = sun.call_args.args
    assert center == (x, y)
    assert endpoint == polar(x, y, outer - width / 2, end)
    assert isclose(end, start + d.sweep * .34)
    assert fade.args[4:7] == (transition_start(start, end), end, width)
    assert stroke == width
    assert isclose(stroke, 14.0 * scale, abs_tol=1e-6)
    assert sun.call_args.kwargs['beam'] == (mode == 'dial')
    assert isclose(sun.call_args.kwargs['ds'], scale)


@pytest.mark.parametrize('mode', ['dial', 'ring'])
def test_track_and_rim_always_have_round_head_and_tail_caps(mode):
    d = dial(mode, shown=None)
    with patch.object(d, '_arc', wraps=d._arc) as arc:
        d._build_base()
    track_call, rim_call = arc.call_args_list[:2]
    assert track_call.kwargs['cap'] is rim_call.kwargs['cap'] is True
    assert track_call.kwargs.get('cap_end') in (None, True)
    assert rim_call.kwargs.get('cap_end') in (None, True)

    r, w = d._geometry(d.size)
    center_r = r - w
    cx = cy = d.size / 2.0

    def cap_probe(angle, outward_sign):
        px, py = polar(cx, cy, center_r, angle)
        rad = radians(angle)
        tx, ty = -sin(rad) * outward_sign, -cos(rad) * outward_sign
        return round(px + tx * w * 0.25), round(py + ty * w * 0.25)

    head_pt = cap_probe(d.start, 1)
    tail_pt = cap_probe(d.start + d.sweep, -1)
    empty_bmp = d._bitmap()
    assert empty_bmp.getpixel(head_pt) == pytest.approx(ImageColor.getrgb(GAUGE['track']), abs=6)
    assert empty_bmp.getpixel(tail_pt) == pytest.approx(ImageColor.getrgb(GAUGE['track']), abs=6)

    filled = dial(mode, shown=.406, color='#6f9279')
    filled_bmp = filled._bitmap()
    assert filled_bmp.getpixel(head_pt) == pytest.approx(ImageColor.getrgb('#6f9279'), abs=6)
    assert filled_bmp.getpixel(tail_pt) == pytest.approx(ImageColor.getrgb(GAUGE['track']), abs=6)


@pytest.mark.parametrize('mode', ['dial', 'ring'])
@pytest.mark.parametrize('fraction', [None, 0, .34, 1])
def test_rim_is_neutral_and_static_below_progress_for_all_data_states(mode, fraction):
    d = dial(mode, shown=fraction)
    layers = Mock()
    with (patch.object(d, '_arc', wraps=d._arc) as arc,
          patch('ui_precision.paint_clear_day', wraps=paint_clear_day) as sun):
        layers.attach_mock(arc, 'arc')
        layers.attach_mock(sun, 'logo')
        d._build_base()
        d._bitmap()
    expected_arcs = ['arc', 'arc', 'arc'] if (mode == 'ring' and fraction == 1) else ['arc', 'arc', 'arc', 'arc']
    assert [entry[0] for entry in layers.mock_calls] == (
        expected_arcs + ['logo'] if fraction else
        ['arc', 'arc', 'logo'] if fraction == 0 else ['arc', 'arc'])
    _, x, y, rim_outer, start, end, width, ink = arc.call_args_list[1].args
    radius, stroke = d._geometry(d.size)
    assert (rim_outer, width) == d._rim_geometry(radius - stroke / 2, stroke)
    assert (start, end) == (d.start, d.start + d.sweep)
    assert ink == GAUGE['track_rim'] == '#F3F7F1'


@pytest.mark.parametrize('mode, fraction, base', [
    ('dial', .406, '#6f9279'),
    ('ring', .184, '#6f9279'),
])
def test_spatial_blend_keeps_leading_base_and_joins_the_sun(mode, fraction, base):
    d = dial(mode, shown=fraction, color=base)
    r, w = d._geometry(d.size)
    end = d.start + d.sweep * fraction
    fade = transition_start(d.start, end)
    assert isclose(fade - end, min(SUN_BLEND_SWEEP, (d.start - end) * SUN_BLEND_RATIO))
    with patch('ui_precision.paint_clear_day'):
        img = d._bitmap()

    def pixel(angle):
        return img.getpixel(tuple(map(int, polar(d.size / 2, d.size / 2, r - w + 1, angle))))

    assert pixel(d.start - 1.5) == pytest.approx(ImageColor.getrgb(base), abs=6)
    assert pixel(d.start + (end - d.start) * 0.35) == pytest.approx(ImageColor.getrgb(base), abs=6)
    samples = [pixel(fade + (end - fade) * s) for s in (.10, .25, .50, .75, .985)]
    assert all(a[0] + 6 < b[0] and a[2] > b[2] for a, b in zip(samples, samples[1:]))
    assert samples[-1] == pytest.approx(ImageColor.getrgb(SUN_ACCENT), abs=8)
    assert pixel(end - 5) == ImageColor.getrgb(GAUGE['track'])


@pytest.mark.parametrize('fraction', [.88, 1.0])
def test_warning_suppresses_sunny_gradient_but_keeps_sun_badge(fraction):
    base = '#a44708'
    d = dial('ring', shown=fraction, color=base)
    r, w = d._geometry(d.size)
    end = d.start + d.sweep * fraction
    with (patch('ui_precision.shade_progress') as gradient,
          patch('ui_precision.paint_clear_day') as sun):
        img = d._bitmap()
    gradient.assert_not_called()
    sun.assert_called_once()
    for ratio in (.15, .50, .95):
        px = img.getpixel(tuple(map(int, polar(d.size / 2, d.size / 2, r - w + 1,
                                               d.start + (end - d.start) * ratio))))
        assert px == pytest.approx(ImageColor.getrgb(base), abs=6)


def test_gradient_is_not_used_for_other_weather_or_zero():
    for d in (dial(weather=None, shown=.35), dial(shown=0), dial(shown=None)):
        with patch('ui_precision.shade_progress') as gradient:
            d._bitmap()
        gradient.assert_not_called()


@pytest.mark.parametrize('fraction', [0, 1])
def test_real_zero_and_full_have_sun_but_missing_value_does_not(fraction):
    with patch('ui_precision.paint_clear_day') as sun:
        dial(shown=None)._bitmap()
        sun.assert_not_called()
        d = dial(shown=fraction)
        d._bitmap()
    assert sun.call_count == 1
    assert d.value == fraction


@pytest.mark.parametrize('mode', ['dial', 'ring'])
def test_beam_overlays_needle_without_tinting_pivot_or_logo(mode):
    d = dial(mode)
    d.available = True
    d._shown = (90 - d.start) / d.sweep
    with patch('ui_precision.paint_clear_day'):
        plain = d._bitmap()
    sunny = d._bitmap()
    cx = cy = d.size // 2
    needle_mid = (cx, cy - 34)
    if mode == 'dial':
        assert sunny.getpixel(needle_mid) != plain.getpixel(needle_mid)
        assert sunny.getpixel(needle_mid) != (251, 191, 36)
    else:
        assert sunny.crop((cx - 12, cy - 60, cx + 12, cy + 12)).tobytes() == (
            plain.crop((cx - 12, cy - 60, cx + 12, cy + 12)).tobytes())
    # Axial fade reaches 0 at the pivot so the bearing stays crisp.
    assert sunny.getpixel((cx, cy)) == plain.getpixel((cx, cy))
    assert sunny.getpixel((cx, cy + 7)) == plain.getpixel((cx, cy + 7))
    radius, stroke = d._geometry(d.size)
    end_pt = (cx, cy - (radius - stroke))
    ox, oy = sun_endpoint((cx, cy), end_pt, stroke, d.detail_scale)
    assert hypot(ox - cx, oy - cy) > radius - stroke / 2.0
    logo = (round(ox), round(oy))
    d.color = '#9e681e'
    assert d._bitmap().getpixel(logo) == sunny.getpixel(logo)


@pytest.mark.parametrize('dense, widths, peak_alphas', [
    (False, (.36, .23), (44, 68)),
    (True, (.46, .30), (56, 88)),
])
@pytest.mark.parametrize('ss', [2, 4])
def test_beam_fades_axially_from_sun_to_zero_at_pivot_keeping_parallel_widths(
        dense, widths, peak_alphas, ss):
    stroke, x, pivot, endpoint = 10, 40, 100, 24
    image = Image.new('RGB', (80 * ss, 120 * ss))
    with patch('ui_gauge_weather.sun_tile', return_value=Image.new('RGBA', (1, 1))):
        paint_clear_day(image, (x, pivot), (x, endpoint), stroke, 0, ss,
                        beam=True, dense=dense)

    # Pivot itself receives alpha=0 (untouched black).
    assert image.getpixel((x * ss, pivot * ss)) == (0, 0, 0)
    mid_row = (endpoint + pivot) * ss // 2
    near_sun_row = endpoint * ss + 2
    mid_r = image.getpixel((x * ss, mid_row))[0]
    sun_r = image.getpixel((x * ss, near_sun_row))[0]
    assert 0 < mid_r < sun_r
    outer_r = image.getpixel((round(x * ss + stroke * ss * (widths[0] + widths[1]) / 2), near_sun_row))[0]
    assert 0 < outer_r < sun_r

    def span(row, min_level):
        cols = [i for i in range(image.width) if image.getpixel((i, row))[0] >= min_level]
        return cols[0], cols[-1]

    outer, inner = peak_alphas
    # Check parallel outer/inner band edges near endpoint and midpoint.
    for row in (near_sun_row, mid_row):
        t = (pivot * ss - row) / ((pivot - endpoint) * ss)
        expected_outer_r = round(251 * round(outer * t) / 255)
        expected_inner_r = round(251 * round(inner * t) / 255) + expected_outer_r // 2
        for width, min_level in ((widths[0], 1), (widths[1], expected_inner_r)):
            half = stroke * ss * width
            assert span(row, min_level) == pytest.approx((floor(x * ss - half), floor(x * ss + half)), abs=1)
    assert not image.crop((0, 0, image.width, endpoint * ss)).getbbox()
    assert not image.crop((0, pivot * ss + 1, image.width, image.height)).getbbox()


def test_diagonal_beam_preserves_parallel_edges():
    image = Image.new('RGB', (560, 560))
    with patch('ui_gauge_weather.sun_tile', return_value=Image.new('RGBA', (1, 1))):
        paint_clear_day(image, (30, 110), (110, 30), 10, 0, 4, beam=True)
    # Near pivot (30, 110) stays dark; near sun (110, 30) is brightest.
    assert image.getpixel((30 * 4, 110 * 4)) == (0, 0, 0)
    rows = [[step for step in range(-16, 17)
             if image.getpixel((x * 4 + step, (140 - x) * 4 + step))[0]]
            for x in (50, 70, 95)]
    assert rows[0] == rows[1] == rows[2]
    assert abs(len(rows[0]) * sqrt(2) / 4 - 2 * .36 * 10) < 1


def test_only_rays_move_and_orbit_sun_stays_within_bounds():
    a, b = (sun_tile(128, frame) for frame in (0, 3))
    assert ImageChops.difference(a, b).getbbox()
    core = (50, 50, 78, 78)
    assert a.crop(core).tobytes() == b.crop(core).tobytes()
    opaque = [y for y in range(36, 92) if a.getpixel((64, y))[3] > 128]
    assert 44 <= len(opaque) <= 45

    d = dial('dial', shown=.5)
    r, w = d._geometry(d.size)
    end_pt = polar(d.size / 2, d.size / 2, r - w, d.start + d.sweep * .5)
    ox, oy = sun_endpoint((d.size / 2, d.size / 2), end_pt, w, d.detail_scale)
    assert oy - SUN_ORBIT_DIAMETER / 2 > 0
    assert oy + SUN_ORBIT_DIAMETER / 2 < d.size


@pytest.mark.parametrize('side, mode, offset', [
    ('speed', 'dial', 0),
    ('context', 'ring', SUN_PHASE_OFFSET_RING),
])
def test_weather_uses_shared_frame_clock_with_ring_offset_and_pauses_offscreen(side, mode, offset):
    d = dial(mode, shown=.34)
    d.demo_side = side
    assert SUN_PERIOD == 20 and SUN_FPS == SUN_STEPS / SUN_PERIOD == 12
    assert d._sun_phase == offset

    def paint():
        d._pending = False

    with patch.object(d, '_sun_visible', return_value=True) as visible:
        with patch.object(d, '_paint', side_effect=paint):
            for i in range(160):
                assert d.frame(10 + i * .125)
                if i == 128:
                    assert d._sun_phase == (round(SUN_STEPS * .8) + offset) % SUN_STEPS
            assert d._sun_phase == (SUN_STEPS - 2 + offset) % SUN_STEPS
            assert d.frame(30)
            assert d._sun_phase == offset
            # Pure resize must not reset the elapsed rotation phase.
            d.configure(300, mode=mode, detail_scale=1.0)
            d._build_base()
            assert d._sun_phase == offset
            visible.return_value = False
            assert not d.frame(34)
            visible.return_value = True
            assert d.frame(40)
            assert d._sun_phase == offset
    reduced = dial(mode, shown=.34, reduced_motion=True)
    assert not reduced.frame(10)
    assert reduced._sun_phase == offset


def test_missing_cjk_readout_uses_cjk_font_and_empty_metrics():
    font_calls = []

    def font_for(key, size, weight='normal'):
        font_calls.append((key, size, weight))
        m = Mock()
        m.metrics.return_value = 20
        return m

    canvas = Mock()
    d = Dial(canvas, font_for, weather=CLEAR_DAY)
    d.configure(272, mode='ring', maximum=1.0)
    d.set_value(None, False)
    d._build_base()
    with (patch('ui_precision.ImageTk.PhotoImage', return_value=Mock()),
          patch('ui_precision.tk.Canvas.create_image', return_value=1),
          patch('ui_precision.tk.Canvas.create_text', side_effect=[2, 3, 4]) as create_text):
        d.attach(0, 0, value_text='窗口未知', unit='上下文占用', status='')
    assert ('dial-value-cjk', TYPE_METRIC_EMPTY, 'bold') in font_calls
    value_call = create_text.call_args_list[0]
    assert value_call.kwargs['text'] == '窗口未知'
    assert value_call.kwargs['fill'] == GAUGE['value_empty']

    font_calls.clear()
    d.set_value(0.184, True)
    d.update_text(value_text='18.4%')
    assert ('dial-value', 24, 'bold') in font_calls
    assert canvas.itemconfigure.call_args.kwargs['fill'] == GAUGE['value']
