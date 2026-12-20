"""Offline mock verification for IP geolocation, weather refresh and fallbacks."""
from __future__ import annotations

import datetime as dt
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

import geo_weather as gw
from backend_server import BenchBackendState, create_app

NOW = dt.datetime(2026, 12, 18, 12, 0, 0)


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _ip_scenario(**overrides):
    data = {
        'province': '广东省',
        'city': '深圳市',
        'district': '南山区',
        'weather_code': 3,
        'temp': 19.6,
        'lat': '22.5455',
        'lon': '114.0683',
    }
    data.update(overrides)
    return data


def _fake_http(scenario, calls=None):
    def http_get(url, *, timeout=4.5, direct_only=False):
        if calls is not None:
            calls.append((url, direct_only))
        if 'whois.pconline.com.cn' in url:
            payload = {
                'pro': scenario['province'],
                'city': scenario['city'],
                'region': scenario['district'],
            }
            return json.dumps(payload, ensure_ascii=False).encode('gbk')
        if 'api.open-meteo.com' in url:
            assert f"latitude={scenario['lat']}" in url, url
            assert f"longitude={scenario['lon']}" in url, url
            return json.dumps({
                'timezone': 'Asia/Shanghai',
                'current': {
                    'weather_code': scenario['weather_code'],
                    'temperature_2m': scenario['temp'],
                    'apparent_temperature': scenario['temp'],
                    'relative_humidity_2m': 60,
                    'wind_speed_10m': 8.0,
                    'is_day': 1,
                },
            }).encode('utf-8')
        raise AssertionError(f'Unexpected URL: {url}')

    return http_get


def _no_os_location(timeout=1.2):
    return None


def test_detect_location_and_weather_refreshes_after_ip_change():
    scenario = _ip_scenario()
    calls = []
    http_get = _fake_http(scenario, calls)

    first = gw.detect_location_and_weather(
        http_get=http_get, os_locator=_no_os_location, now_dt=NOW,
    )
    assert first['ok'] is True
    assert first['location_name'] == '深圳 · 南山区'
    assert first['season'] == 'winter'
    assert first['weather'] == 'cloudy'
    assert first['weather_label'] == '阴天多云'
    assert first['latitude'] == pytest.approx(22.5455)
    assert first['longitude'] == pytest.approx(114.0683)
    assert first['temperature_c'] == pytest.approx(19.6)
    assert first['source'] == 'pconline-direct+open-meteo'

    scenario.update(_ip_scenario(
        province='北京市', city='北京市', district='朝阳区',
        weather_code=0, temp=-1.5, lat='39.9042', lon='116.4074',
    ))
    second = gw.detect_location_and_weather(
        http_get=http_get, os_locator=_no_os_location, now_dt=NOW,
    )
    assert second['ok'] is True
    assert second['location_name'] == '北京 · 朝阳区'
    assert second['season'] == 'winter'
    assert second['weather'] == 'clear-day'
    assert second['weather_label'] == '晴朗'
    assert second['latitude'] == pytest.approx(39.9042)
    assert second['longitude'] == pytest.approx(116.4074)
    assert second['temperature_c'] == pytest.approx(-1.5)
    assert second['location_name'] != first['location_name']
    assert second['weather'] != first['weather']
    weather_urls = [url for url, _ in calls if 'api.open-meteo.com' in url]
    assert len(weather_urls) == 2
    assert 'latitude=22.5455' in weather_urls[0]
    assert 'latitude=39.9042' in weather_urls[1]
    summary = gw.format_geo_summary(second)
    assert '北京 · 朝阳区' in summary and '晴朗' in summary


def test_geo_service_keeps_cached_snapshot_until_refresh():
    scenario = _ip_scenario()
    http_get = _fake_http(scenario)
    fetches = {'count': 0}

    def fetch():
        fetches['count'] += 1
        return gw.detect_location_and_weather(
            http_get=http_get, os_locator=_no_os_location, now_dt=NOW,
        )

    received = []
    svc = gw.GeoWeatherService(on_snapshot=lambda snap: received.append(snap),
                               fetcher=fetch, interval=900.0)
    svc.start(immediate=True)
    try:
        assert _wait_for(lambda: len(received) >= 1)
        assert svc.snapshot()['location_name'] == '深圳 · 南山区'
        assert svc.snapshot()['weather'] == 'cloudy'
        assert fetches['count'] == 1

        scenario.update(_ip_scenario(
            province='北京市', city='北京市', district='朝阳区',
            weather_code=0, temp=-1.5, lat='39.9042', lon='116.4074',
        ))
        time.sleep(0.25)
        assert fetches['count'] == 1
        assert svc.snapshot()['location_name'] == '深圳 · 南山区'
        assert svc.snapshot()['weather'] == 'cloudy'

        svc.refresh_now()
        assert _wait_for(lambda: len(received) >= 2)
        assert fetches['count'] == 2
        latest = svc.snapshot()
        assert latest['location_name'] == '北京 · 朝阳区'
        assert latest['weather'] == 'clear-day'
        assert latest['temperature_c'] == pytest.approx(-1.5)
        assert received[-1]['location_name'] == '北京 · 朝阳区'
    finally:
        svc.stop()
        if svc._thread is not None:
            svc._thread.join(timeout=2.0)


def test_backend_geo_sync_updates_on_ip_change_and_manual_override_holds():
    scenario = _ip_scenario()
    http_get = _fake_http(scenario)
    state = BenchBackendState(
        use_live_host=False,
        initial_season='spring',
        initial_weather='snowy',
        auto_weather=False,
        allow_geo_sync=True,
        is_capture=False,
    )
    state.geo_service._fetcher = lambda: gw.detect_location_and_weather(
        http_get=http_get, os_locator=_no_os_location, now_dt=NOW,
    )
    try:
        with TestClient(create_app(state)) as client:
            res = client.post('/api/geo/sync')
            assert res.status_code == 200
            assert res.json()['autoWeather'] is True
            assert _wait_for(
                lambda: state.geo_snapshot is not None
                and state.geo_snapshot.get('location_name') == '深圳 · 南山区'
                and not state.geo_syncing
            )
            assert state.season == 'winter'
            assert state.weather == 'cloudy'

            scenario.update(_ip_scenario(
                province='北京市', city='北京市', district='朝阳区',
                weather_code=0, temp=-1.5, lat='39.9042', lon='116.4074',
            ))
            res = client.post('/api/geo/sync')
            assert res.status_code == 200
            assert _wait_for(
                lambda: state.geo_snapshot is not None
                and state.geo_snapshot.get('location_name') == '北京 · 朝阳区'
                and state.weather == 'clear-day'
            )
            assert state.season == 'winter'
            assert state.auto_weather is True

            res = client.post('/api/theme', json={
                'season': 'autumn', 'weather': 'rainy', 'autoSync': False,
            })
            assert res.status_code == 200
            assert res.json()['autoWeather'] is False
            assert state.season == 'autumn' and state.weather == 'rainy'
            assert state.geo_service._enabled is False

            scenario.update(_ip_scenario(
                province='广东省', city='广州市', district='天河区',
                weather_code=45, temp=21.0, lat='23.1291', lon='113.2644',
            ))
            state.geo_service.refresh_now()
            assert _wait_for(
                lambda: state.geo_snapshot is not None
                and state.geo_snapshot.get('location_name') == '广州 · 天河区'
            )
            assert state.auto_weather is False
            assert state.season == 'autumn'
            assert state.weather == 'rainy'

            res = client.post('/api/geo/toggle', json={'enabled': True})
            assert res.status_code == 200
            assert _wait_for(
                lambda: state.weather == 'cloudy' and state.season == 'winter'
                and not state.geo_syncing
            )
            assert state.auto_weather is True
            assert state.geo_snapshot['location_name'] == '广州 · 天河区'
            assert state.geo_snapshot['weather'] == 'cloudy'
    finally:
        state.stop()
        if state.geo_service._thread is not None:
            state.geo_service._thread.join(timeout=2.0)


def test_detect_location_falls_back_across_providers_and_hemisphere():
    calls = []

    def http_get(url, *, timeout=4.5, direct_only=False):
        calls.append((url, direct_only))
        if 'pconline' in url or 'myip.ipip.net' in url:
            raise OSError('domestic endpoint unavailable')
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
            assert 'latitude=-33.8688' in url and 'longitude=151.2093' in url
            return json.dumps({
                'timezone': 'Australia/Sydney',
                'current': {'weather_code': 0, 'temperature_2m': 25.4, 'is_day': 1},
            }).encode('utf-8')
        raise OSError('unexpected')

    snap = gw.detect_location_and_weather(
        http_get=http_get, os_locator=_no_os_location, now_dt=NOW,
    )
    assert snap['ok'] is True
    assert snap['status'] == 'synced'
    assert snap['location_name'] == 'Sydney'
    assert snap['latitude'] == pytest.approx(-33.8688)
    assert snap['season'] == 'summer'
    assert snap['weather'] == 'clear-day'
    assert snap['source'] == 'ip-api+open-meteo'
    assert any('pconline' in url and direct for url, direct in calls)
    assert any('ipip' in url and direct for url, direct in calls)
    assert any('ip-api.com' in url and not direct for url, direct in calls)


def test_detect_location_partial_offline_and_geocode_fallbacks():
    scenario = _ip_scenario()

    def http_get_weather_fails(url, *, timeout=4.5, direct_only=False):
        if 'pconline' in url:
            return json.dumps({
                'pro': scenario['province'], 'city': scenario['city'],
                'region': scenario['district'],
            }, ensure_ascii=False).encode('gbk')
        raise OSError('weather endpoint down')

    partial = gw.detect_location_and_weather(
        http_get=http_get_weather_fails, os_locator=_no_os_location, now_dt=NOW,
    )
    assert partial['ok'] is False
    assert partial['status'] == 'partial'
    assert partial['location_name'] == '深圳 · 南山区'
    assert partial['latitude'] == pytest.approx(22.5455)
    assert partial['weather'] is None
    assert partial['weather_label'] is None
    assert '天气获取失败' in partial['error']
    summary = gw.format_geo_summary(partial)
    assert '深圳 · 南山区' in summary and '天气服务暂不可用' in summary

    offline = gw.detect_location_and_weather(
        http_get=lambda *a, **kw: (_ for _ in ()).throw(OSError('offline')),
        os_locator=_no_os_location, now_dt=NOW,
    )
    assert offline['ok'] is False
    assert offline['status'] == 'offline'
    assert offline['location_name'] == '本机时区'
    assert offline['season'] == 'winter'
    assert offline['weather'] is None
    assert offline['source'] == 'offline-clock'
    assert '本地日期' in gw.format_geo_summary(offline)

    def http_get_geo_fails(url, *, timeout=4.5, direct_only=False):
        if 'pconline' in url:
            return json.dumps({
                'pro': '广东省', 'city': '未知小镇', 'region': '',
            }, ensure_ascii=False).encode('gbk')
        raise OSError('geocoding down')

    unknown = gw.detect_location_and_weather(
        http_get=http_get_geo_fails, os_locator=_no_os_location, now_dt=NOW,
    )
    assert unknown['ok'] is False
    assert unknown['status'] == 'offline'
    assert unknown['weather'] is None


def test_geo_service_recovers_after_fetcher_exception():
    attempts = {'count': 0}
    received = []

    def fetch():
        attempts['count'] += 1
        if attempts['count'] == 1:
            raise RuntimeError('temporary failure')
        return {
            'ok': True, 'status': 'synced', 'location_name': '北京',
            'season': 'winter', 'weather': 'clear-day', 'weather_label': '晴朗',
            'temperature_c': -1.5, 'updated_at': '12:00:00', 'timestamp': 1.0,
        }

    svc = gw.GeoWeatherService(on_snapshot=lambda snap: received.append(snap),
                               fetcher=fetch, interval=900.0)
    svc.start(immediate=True)
    try:
        assert _wait_for(lambda: len(received) >= 1)
        assert received[0]['ok'] is False
        assert received[0]['status'] == 'error'
        assert 'temporary failure' in received[0]['error']
        svc.refresh_now()
        assert _wait_for(lambda: len(received) >= 2)
        assert attempts['count'] == 2
        assert svc.snapshot()['ok'] is True
        assert svc.snapshot()['location_name'] == '北京'
        assert svc.snapshot()['weather'] == 'clear-day'
    finally:
        svc.stop()
        if svc._thread is not None:
            svc._thread.join(timeout=2.0)
