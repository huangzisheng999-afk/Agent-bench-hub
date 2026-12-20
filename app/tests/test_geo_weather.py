"""Unit & UI tests for local geolocation season/weather auto-switching."""
from __future__ import annotations

import datetime as dt
import json
import threading
import tkinter as tk

import pytest

import geo_weather as gw
from ui_cloudy import CLOUDY, DEFAULT_VARIANT
from ui_gauge_weather import CLEAR_DAY
from ui_personalize import PersonalizePage
from ui_rainy import RAINY
from ui_snowy import SNOWY


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_resolve_season_northern_and_southern_hemisphere():
    # Northern hemisphere
    assert gw.resolve_season(dt.date(2026, 4, 10), latitude=22.5) == 'spring'
    assert gw.resolve_season(dt.date(2026, 7, 15), latitude=39.9) == 'summer'
    assert gw.resolve_season(dt.date(2026, 11, 28), latitude=22.5) == 'autumn'
    assert gw.resolve_season(dt.date(2026, 1, 15), latitude=45.8) == 'winter'
    # Southern hemisphere flips by 6 months
    assert gw.resolve_season(dt.date(2026, 11, 28), latitude=-33.9) == 'spring'
    assert gw.resolve_season(dt.date(2026, 1, 15), latitude=-33.9) == 'summer'
    assert gw.resolve_season(dt.date(2026, 4, 10), latitude=-33.9) == 'autumn'
    assert gw.resolve_season(dt.date(2026, 7, 15), latitude=-33.9) == 'winter'


def test_map_wmo_to_weather_covers_all_four_modes():
    assert gw.map_wmo_to_weather(0)[0] == CLEAR_DAY
    assert gw.map_wmo_to_weather(1)[0] == CLEAR_DAY
    assert gw.map_wmo_to_weather(2)[0] == CLOUDY
    assert gw.map_wmo_to_weather(3)[0] == CLOUDY
    assert gw.map_wmo_to_weather(45)[0] == CLOUDY
    assert gw.map_wmo_to_weather(48)[0] == CLOUDY
    for code in (51, 55, 61, 63, 65, 80, 82):
        assert gw.map_wmo_to_weather(code)[0] == RAINY
    for code in (71, 73, 75, 77, 85, 86):
        assert gw.map_wmo_to_weather(code)[0] == SNOWY
    for code in range(40, 50):
        assert gw.map_wmo_to_weather(code)[0] == CLOUDY
    for code in range(90, 100):
        assert gw.map_wmo_to_weather(code)[0] == RAINY
    assert gw.map_wmo_to_weather('invalid')[0] == CLOUDY


def test_clean_city_query_strips_suffixes_safely():
    assert gw.clean_city_query('深圳市') == '深圳'
    assert gw.clean_city_query('广东省') == '广东'
    assert gw.clean_city_query('南山区') == '南山'
    assert gw.clean_city_query('沙市') == '沙市'


def test_detect_location_and_weather_pconline_direct_and_open_meteo():
    calls = []

    def fake_http(url, *, timeout=4.5, direct_only=False):
        calls.append((url, direct_only))
        if 'pconline.com.cn' in url:
            assert direct_only is True
            payload = {
                'pro': '广东省',
                'city': '深圳市',
                'region': '南山区',
            }
            return json.dumps(payload, ensure_ascii=False).encode('gbk')
        if 'api.open-meteo.com' in url:
            assert 'latitude=22.5455' in url
            assert 'longitude=114.0683' in url
            return json.dumps({
                'timezone': 'Asia/Shanghai',
                'current': {
                    'weather_code': 3,
                    'temperature_2m': 19.6,
                    'apparent_temperature': 19.8,
                    'relative_humidity_2m': 68,
                    'wind_speed_10m': 6.4,
                    'is_day': 0,
                },
            }).encode('utf-8')
        raise AssertionError(f'Unexpected URL: {url}')

    snap = gw.detect_location_and_weather(
        http_get=fake_http,
        os_locator=lambda timeout=1.0: None,
        now_dt=dt.datetime(2026, 11, 28, 19, 45, 0),
    )
    assert snap['ok'] is True
    assert snap['status'] == 'synced'
    assert snap['location_name'] == '深圳 · 南山区'
    assert snap['season'] == 'autumn'
    assert snap['weather'] == CLOUDY
    assert snap['weather_label'] == '阴天多云'
    assert snap['temperature_c'] == pytest.approx(19.6)
    assert 'pconline-direct' in snap['source']
    assert '深圳 · 南山区' in gw.format_geo_summary(snap)


def test_detect_location_southern_hemisphere_and_offline_fallback():
    def sydney_http(url, *, timeout=4.5, direct_only=False):
        if 'pconline' in url or 'myip.ipip.net' in url:
            raise OSError('skip domestic')
        if 'ip-api.com' in url:
            return json.dumps({
                'status': 'success',
                'country': 'Australia',
                'regionName': 'New South Wales',
                'city': 'Sydney',
                'lat': -33.8688,
                'lon': 151.2093,
                'timezone': 'Australia/Sydney',
            }).encode('utf-8')
        if 'api.open-meteo.com' in url:
            return json.dumps({
                'timezone': 'Australia/Sydney',
                'current': {'weather_code': 0, 'temperature_2m': 25.4, 'is_day': 1},
            }).encode('utf-8')
        raise OSError('unexpected')

    snap = gw.detect_location_and_weather(
        http_get=sydney_http,
        os_locator=lambda timeout=1.0: (-33.8688, 151.2093),
        now_dt=dt.datetime(2026, 11, 28, 12, 0, 0),
    )
    assert snap['ok'] is True
    assert snap['season'] == 'spring'
    assert snap['weather'] == CLEAR_DAY
    assert 'windows+' in snap['source']

    # Completely offline -> keeps local season, weather stays None
    off = gw.detect_location_and_weather(
        http_get=lambda *a, **kw: (_ for _ in ()).throw(OSError('offline')),
        os_locator=lambda timeout=1.0: None,
        now_dt=dt.datetime(2026, 11, 28, 12, 0, 0),
    )
    assert off['ok'] is False
    assert off['status'] == 'offline'
    assert off['season'] == 'autumn'
    assert off['weather'] is None
    assert '离线' in gw.format_geo_summary(off) or '本地日期' in gw.format_geo_summary(off)


def test_geo_weather_service_background_poll():
    done = threading.Event()
    received = []

    def fake_fetch():
        return {
            'ok': True,
            'status': 'synced',
            'location_name': '哈尔滨',
            'season': 'winter',
            'weather': SNOWY,
            'weather_label': '中雪',
            'temperature_c': -12.0,
            'updated_at': '20:00:00',
            'timestamp': 100.0,
        }

    def on_snap(s):
        received.append(s)
        done.set()

    svc = gw.GeoWeatherService(on_snapshot=on_snap, fetcher=fake_fetch, interval=60.0)
    svc.start(immediate=True)
    try:
        assert done.wait(timeout=3.0)
        assert len(received) == 1
        assert received[0]['weather'] == SNOWY
        assert svc.snapshot()['location_name'] == '哈尔滨'
    finally:
        svc.stop()


def test_personalize_geo_auto_bar_and_manual_override():
    root = _tk_root()
    try:
        class StubApp:
            ui_scale = 1.0
            _closing = False
            _theme_season = 'autumn'
            _weather_mode = CLOUDY
            _cloud_variant = DEFAULT_VARIANT
            _auto_weather_enabled = True
            _geo_weather_syncing = False
            _geo_weather_snapshot = {
                'ok': True,
                'status': 'synced',
                'location_name': '深圳 · 南山区',
                'latitude': 22.5455,
                'longitude': 114.0683,
                'season': 'autumn',
                'weather': CLOUDY,
                'weather_label': '阴天多云',
                'temperature_c': 19.6,
                'updated_at': '19:49:14',
            }
            footer_text = tk.StringVar(root, value='')
            sync_calls = 0

            def apply_personalization(self, *, season=None, weather=None, cloud_variant=..., layout=None, auto_sync=False):
                if not auto_sync:
                    self._auto_weather_enabled = False
                if season is not None:
                    self._theme_season = season
                if weather is not None:
                    self._weather_mode = weather
                if cloud_variant is not ...:
                    self._cloud_variant = cloud_variant
                page.scene.render()

            def set_auto_weather(self, enabled, *, sync_now=True):
                self._auto_weather_enabled = bool(enabled)
                if enabled and sync_now:
                    self.sync_calls += 1
                page.scene.render()

            def sync_geo_weather(self, *, reason='manual'):
                self.sync_calls += 1
                page.scene.render()

        stub = StubApp()
        page = PersonalizePage(root, stub)
        page.pack(fill='both', expand=True)
        page.scene._width = 1140.0
        page.scene.render()

        assert not page.scene.winfo_children()
        assert not [i for i in page.scene.find_all()
                    if page.scene.type(i) in ('oval', 'polygon')]
        texts = [page.scene.itemcget(i, 'text')
                 for i in page.scene.find_all()
                 if page.scene.type(i) == 'text']
        assert any('跟随本机位置自动切换' in t for t in texts)
        assert any('深圳 · 南山区' in t for t in texts)

        # Clicking manual weather disables auto-follow while keeping geo snapshot visible
        page.handle_action(('weather', SNOWY))
        assert stub._auto_weather_enabled is False
        assert stub._weather_mode == SNOWY
        texts_manual = [page.scene.itemcget(i, 'text')
                        for i in page.scene.find_all()
                        if page.scene.type(i) == 'text']
        assert any('开启自动跟随' in t for t in texts_manual)

        # Clicking toggle_auto re-enables auto mode and triggers sync
        page.handle_action(('geo', 'toggle_auto'))
        assert stub._auto_weather_enabled is True
        assert stub.sync_calls == 1

        # Clicking sync_now triggers refresh
        page.handle_action(('geo', 'sync_now'))
        assert stub.sync_calls == 2

        # Narrow responsive reflow works cleanly with zero native widgets
        page.scene._width = 680.0
        page.scene.render()
        assert not page.scene.winfo_children()
    finally:
        for child in list(root.winfo_children()):
            child.destroy()
