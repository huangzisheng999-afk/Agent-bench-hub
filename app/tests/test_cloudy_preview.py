import json
from pathlib import Path
from zipfile import ZipFile

from PIL import ImageChops
import pytest

import ui_cloudy as cloud
import ui_demo_style as design
from ui_precision import Dial

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = Path(__file__).parent/'fixtures'/'bench-cloudy-c-cool.penpot'


def dial(variant, *, value=81.2, ring=False, dpi=1, reduced=False):
    d = Dial(None, None, weather=cloud.CLOUDY, reduced_motion=reduced)
    d.cloud_variant = variant
    d.configure(272*dpi, mode='ring' if ring else 'dial',
                maximum=1 if ring else 200, detail_scale=dpi)
    d.set_value(value, available=value is not None)
    d._build_base()
    return d


@pytest.mark.parametrize('variant', cloud.VARIANTS)
@pytest.mark.parametrize('dpi', (1, 1.25, 1.5, 2))
def test_both_depths_and_image_bounds_at_supported_dpi(variant, dpi):
    for is_ring, value in ((False, 81.2), (True, .184), (True, .88)):
        d = dial(variant, value=value, ring=is_ring, dpi=dpi)
        r, w = d._geometry(d.size)
        icons = tuple(d._cloud_layout(d._shown, r-w))
        assert {icon.depth for icon in icons} == {'front','behind'}
        for icon in icons:
            # The visible SVG path occupies x≈24..104 and y≈38..89 of viewBox 128.
            assert 0 < icon.x - icon.width*.32 < icon.x + icon.width*.32 < d.size
            assert 0 < icon.y - icon.width*.22 < icon.y + icon.width*.22 < d.size


def test_front_and_back_use_the_actual_progress_paint_as_separator(monkeypatch):
    d = dial('a', ring=True, value=.184)
    radius, width = d._geometry(d.size)
    rear, fore = d._cloud_layout(d._shown, radius-width)
    def pixel(im, icon):
        return im.getpixel((round(icon.x), round(icon.y)))
    wrapped = cloud.paint
    full = d._bitmap()
    monkeypatch.setattr(cloud, 'paint', lambda *args: None)
    no_cloud = d._bitmap()
    # At their anchor the rear logo is hidden, the front logo changes the bar.
    assert pixel(full, rear) == pixel(no_cloud, rear)
    assert pixel(full, fore) != pixel(no_cloud, fore)
    assert ImageChops.difference(full, no_cloud).getbbox()
    for value in (0, None):
        empty = dial('b', ring=True, value=value)
        clean = empty._bitmap()
        with monkeypatch.context() as m:
            m.setattr(cloud, 'paint', wrapped)
            assert not ImageChops.difference(clean, empty._bitmap()).getbbox()


def test_logo_floats_but_visibility_and_reduced_motion_pause_clock():
    d = dial('a')
    d._motion_visible = lambda: True
    d._paint = lambda: None
    assert d.frame(now=4)
    assert d.frame(now=4.1)
    assert d._cloud_phase > 0
    phase = d._cloud_phase
    d._motion_visible = lambda: False
    assert not d.frame(now=6)
    d._motion_visible = lambda: True
    assert d.frame(now=12)
    assert d._cloud_phase == phase
    d._reduced_motion = True
    assert not d.frame(now=12.15)
    assert d._cloud_phase == phase
    assert cloud.lift(0, cloud.STEPS//2) == -3


def test_subpixel_pose_still_renders_without_crossing_old_rounding_boundary():
    d = dial('c')
    r, w = d._geometry(d.size)
    d._cloud_phase = 24
    before_icons = tuple(d._cloud_layout(d._shown, r-w))
    before = d._bitmap()
    d._cloud_phase += .25
    after_icons = tuple(d._cloud_layout(d._shown, r-w))
    assert [round(c.y*d.ss) for c in before_icons] == [round(c.y*d.ss) for c in after_icons]
    assert ImageChops.difference(before, d._bitmap()).getbbox()


def test_cloud_cadence_rejects_out_of_range():
    assert cloud.PERIOD == 3
    with pytest.raises(ValueError):
        design.decode_cloud_motion([{'name': design.CLOUD_FPS_LAYER, 'characters': '61'}])
