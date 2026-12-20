"""Local geolocation, hemisphere-aware season resolution, and live weather sync.

Location detection prioritizes:
1. Windows native Location Service (when Ready with valid coordinates).
2. Direct-connection IP geolocation (bypassing system proxy/VPN so domestic
   ISPs resolve the machine's true physical city rather than a proxy exit node).
3. Global IP geolocation fallback + Open-Meteo geocoding / built-in city table.
4. Offline fallback that still resolves the real local season from the system
   date and timezone without inventing a fake weather condition.
"""
from __future__ import annotations

import concurrent.futures as _futures
import datetime as _dt
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request

from ui_weather_palette import SEASON_META, normalize_season

VALID_WEATHERS = (
    'clear-day',
    'cloudy',
    'rainy',
    'snowy',
)

RAIN_LEVELS = ('light', 'moderate', 'heavy')


def normalize_weather(value):
    return value if value in VALID_WEATHERS else 'clear-day'


DEFAULT_REFRESH_SECONDS = 900.0
MIN_MANUAL_INTERVAL_SECONDS = 5.0

CITY_COORDS = {
    '北京': (39.9042, 116.4074, 'Asia/Shanghai'),
    '上海': (31.2304, 121.4737, 'Asia/Shanghai'),
    '广州': (23.1291, 113.2644, 'Asia/Shanghai'),
    '深圳': (22.5455, 114.0683, 'Asia/Shanghai'),
    '杭州': (30.2741, 120.1551, 'Asia/Shanghai'),
    '成都': (30.5728, 104.0668, 'Asia/Shanghai'),
    '南京': (32.0603, 118.7969, 'Asia/Shanghai'),
    '武汉': (30.5928, 114.3055, 'Asia/Shanghai'),
    '西安': (34.3416, 108.9398, 'Asia/Shanghai'),
    '重庆': (29.5630, 106.5516, 'Asia/Shanghai'),
    '天津': (39.0842, 117.2009, 'Asia/Shanghai'),
    '苏州': (31.2989, 120.5853, 'Asia/Shanghai'),
    '郑州': (34.7466, 113.6253, 'Asia/Shanghai'),
    '长沙': (28.2282, 112.9388, 'Asia/Shanghai'),
    '沈阳': (41.8057, 123.4315, 'Asia/Shanghai'),
    '青岛': (36.0671, 120.3826, 'Asia/Shanghai'),
    '大连': (38.9140, 121.6147, 'Asia/Shanghai'),
    '厦门': (24.4798, 118.0894, 'Asia/Shanghai'),
    '哈尔滨': (45.8038, 126.5350, 'Asia/Shanghai'),
    '昆明': (25.0389, 102.7183, 'Asia/Shanghai'),
    '珠海': (22.2710, 113.5767, 'Asia/Shanghai'),
    '佛山': (23.0215, 113.1214, 'Asia/Shanghai'),
    '东莞': (23.0205, 113.7518, 'Asia/Shanghai'),
    '福州': (26.0745, 119.2965, 'Asia/Shanghai'),
    '合肥': (31.8206, 117.2272, 'Asia/Shanghai'),
    '济南': (36.6512, 117.1201, 'Asia/Shanghai'),
    '长春': (43.8171, 125.3235, 'Asia/Shanghai'),
    '石家庄': (38.0428, 114.5149, 'Asia/Shanghai'),
    '太原': (37.8706, 112.5489, 'Asia/Shanghai'),
    '南昌': (28.6820, 115.8579, 'Asia/Shanghai'),
    '南宁': (22.8170, 108.3665, 'Asia/Shanghai'),
    '贵阳': (26.6470, 106.6302, 'Asia/Shanghai'),
    '海口': (20.0440, 110.1983, 'Asia/Shanghai'),
    '三亚': (18.2528, 109.5120, 'Asia/Shanghai'),
    '兰州': (36.0611, 103.8343, 'Asia/Shanghai'),
    '银川': (38.4872, 106.2309, 'Asia/Shanghai'),
    '西宁': (36.6171, 101.7782, 'Asia/Shanghai'),
    '呼和浩特': (40.8426, 111.7492, 'Asia/Shanghai'),
    '乌鲁木齐': (43.8256, 87.6168, 'Asia/Shanghai'),
    '拉萨': (29.6525, 91.1721, 'Asia/Shanghai'),
    '香港': (22.3193, 114.1694, 'Asia/Hong_Kong'),
    '澳门': (22.1987, 113.5439, 'Asia/Macau'),
    '台北': (25.0330, 121.5654, 'Asia/Taipei'),
}

_WMO_MAP = {
    0: ('clear-day', '晴朗'),
    1: ('clear-day', '大部晴朗'),
    2: ('cloudy', '局部多云'),
    3: ('cloudy', '阴天多云'),
    45: ('cloudy', '多云'),
    48: ('cloudy', '阴冷多云'),
    51: ('rainy', '小毛毛雨'),
    53: ('rainy', '毛毛雨'),
    55: ('rainy', '密毛毛雨'),
    56: ('rainy', '冻毛毛雨'),
    57: ('rainy', '强冻毛毛雨'),
    61: ('rainy', '小雨'),
    63: ('rainy', '中雨'),
    65: ('rainy', '大雨'),
    66: ('rainy', '小冻雨'),
    67: ('rainy', '大冻雨'),
    71: ('snowy', '小雪'),
    73: ('snowy', '中雪'),
    75: ('snowy', '大雪'),
    77: ('snowy', '雪粒'),
    80: ('rainy', '小阵雨'),
    81: ('rainy', '阵雨'),
    82: ('rainy', '强阵雨'),
    85: ('snowy', '小阵雪'),
    86: ('snowy', '大阵雪'),
    95: ('rainy', '强降雨'),
    96: ('rainy', '强降雨伴冰雹'),
    99: ('rainy', '暴雨伴冰雹'),
}


def resolve_season(when=None, latitude=None):
    """Resolve meteorological season ('spring'|'summer'|'autumn'|'winter') by date & hemisphere."""
    dt = when if when is not None else _dt.datetime.now()
    month = int(getattr(dt, 'month', dt))
    southern = False
    if latitude is not None:
        try:
            southern = float(latitude) < 0.0
        except (TypeError, ValueError):
            southern = False
    if month in (3, 4, 5):
        key = 'autumn' if southern else 'spring'
    elif month in (6, 7, 8):
        key = 'winter' if southern else 'summer'
    elif month in (9, 10, 11):
        key = 'spring' if southern else 'autumn'
    else:
        key = 'summer' if southern else 'winter'
    return normalize_season(key)


def map_wmo_to_weather(code, *, is_day=True):
    """Map a WMO weather code to one of the four supported Bench weather modes."""
    try:
        code_int = int(code)
    except (TypeError, ValueError, OverflowError):
        return ('cloudy', '多云')
    if code_int in _WMO_MAP:
        return _WMO_MAP[code_int]
    if 50 <= code_int <= 69 or 80 <= code_int <= 84:
        return ('rainy', '降雨')
    if 70 <= code_int <= 79 or 85 <= code_int <= 89:
        return ('snowy', '降雪')
    if 90 <= code_int <= 99:
        return ('rainy', '强降雨')
    if 40 <= code_int <= 49:
        return ('cloudy', '多云')
    return ('cloudy', '多云')


def clean_city_query(name):
    """Strip Chinese administrative suffixes when safe for geocoding queries."""
    text = str(name or '').strip()
    if not text:
        return ''
    for suffix in ('特别行政区', '自治区', '自治州', '地区', '省', '市', '区', '县', '盟'):
        if text.endswith(suffix) and len(text) - len(suffix) >= 2:
            return text[:-len(suffix)]
    return text


def format_latitude(latitude):
    if latitude is None:
        return ''
    try:
        lat = float(latitude)
    except (TypeError, ValueError):
        return ''
    hem = 'N' if lat >= 0 else 'S'
    return f'{abs(lat):.1f}°{hem}'


def _default_http_get(url, *, timeout=4.5, direct_only=False):
    headers = {'User-Agent': 'AgentBenchWeatherSync/1.0'}
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    openers = [direct] if direct_only else [direct, urllib.request.build_opener()]
    last_err = None
    for opener in openers:
        try:
            req = urllib.request.Request(url, headers=headers)
            with opener.open(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
    raise last_err if last_err is not None else OSError('HTTP request failed')


def _default_os_locator(timeout=1.2):
    """Probe Windows native Location Service if available and granted."""
    if os.name != 'nt':
        return None
    ps = (
        "Add-Type -AssemblyName System.Device; "
        "$w = New-Object System.Device.Location.GeoCoordinateWatcher; "
        "$null = $w.TryStart($false, [TimeSpan]::FromMilliseconds(900)); "
        "Start-Sleep -Milliseconds 350; "
        "$loc = $w.Position.Location; "
        "if ($w.Status -eq 'Ready' -and -not $loc.IsUnknown) { "
        "Write-Output ($loc.Latitude.ToString('F5',[System.Globalization.CultureInfo]::InvariantCulture)"
        " + ',' + $loc.Longitude.ToString('F5',[System.Globalization.CultureInfo]::InvariantCulture)) }; "
        "$w.Dispose()"
    )
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        res = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', ps],
            capture_output=True, text=True, timeout=max(1.5, timeout + 0.6),
            creationflags=creationflags,
        )
    except Exception:
        return None
    out = (res.stdout or '').strip()
    if ',' not in out:
        return None
    try:
        lat_s, lon_s = out.splitlines()[-1].split(',', 1)
        return float(lat_s), float(lon_s)
    except (ValueError, IndexError):
        return None


def _geocode_city(city_name, *, http_get, timeout=4.5):
    query = clean_city_query(city_name)
    if not query:
        return None
    if query in CITY_COORDS:
        lat, lon, tz = CITY_COORDS[query]
        return {'latitude': lat, 'longitude': lon, 'timezone': tz, 'name': query}
    url = 'https://geocoding-api.open-meteo.com/v1/search?' + urllib.parse.urlencode({
        'name': query,
        'count': 1,
        'language': 'zh',
    })
    try:
        raw = http_get(url, timeout=timeout, direct_only=False)
        data = json.loads(raw.decode('utf-8', 'replace'))
        results = data.get('results') or []
        if results:
            first = results[0]
            return {
                'latitude': float(first['latitude']),
                'longitude': float(first['longitude']),
                'timezone': str(first.get('timezone') or ''),
                'name': str(first.get('name') or query),
            }
    except Exception:
        pass
    return None


def _probe_ip_geo(*, http_get, timeout=4.0):
    """Identify true physical location via direct domestic IP endpoints first, then global."""
    # 1. PConline (direct only, skips proxy/VPN tunnel)
    try:
        raw = http_get('https://whois.pconline.com.cn/ipJson.jsp?json=true',
                       timeout=timeout, direct_only=True)
        txt = raw.decode('gbk', 'replace').strip()
        data = json.loads(txt)
        city = str(data.get('city') or '').strip()
        pro = str(data.get('pro') or '').strip()
        region = str(data.get('region') or '').strip()
        if city or pro:
            return {
                'country': '中国',
                'province': pro,
                'city': city or pro,
                'district': region,
                'latitude': None,
                'longitude': None,
                'timezone': 'Asia/Shanghai',
                'source': 'pconline-direct',
            }
    except Exception:
        pass

    # 2. IPIP.net (direct only)
    try:
        raw = http_get('https://myip.ipip.net/json',
                       timeout=timeout, direct_only=True)
        data = json.loads(raw.decode('utf-8', 'replace'))
        loc = (data.get('data') or {}).get('location') or []
        if data.get('ret') == 'ok' and len(loc) >= 3:
            country, pro, city = (str(loc[0] or '').strip(),
                                  str(loc[1] or '').strip(),
                                  str(loc[2] or '').strip())
            district = str(loc[3] or '').strip() if len(loc) > 3 else ''
            if city or pro:
                return {
                    'country': country or '中国',
                    'province': pro,
                    'city': city or pro,
                    'district': district,
                    'latitude': None,
                    'longitude': None,
                    'timezone': 'Asia/Shanghai' if country == '中国' else '',
                    'source': 'ipip-direct',
                }
    except Exception:
        pass

    # 3. Global fallback (ip-api.com then ipinfo.io, direct first)
    for url, kind in (('http://ip-api.com/json/?lang=zh-CN', 'ip-api'),
                      ('https://ipinfo.io/json', 'ipinfo')):
        try:
            raw = http_get(url, timeout=timeout, direct_only=False)
            data = json.loads(raw.decode('utf-8', 'replace'))
            if kind == 'ip-api' and data.get('status') == 'success':
                return {
                    'country': str(data.get('country') or '').strip(),
                    'province': str(data.get('regionName') or '').strip(),
                    'city': str(data.get('city') or '').strip(),
                    'district': '',
                    'latitude': float(data['lat']) if data.get('lat') is not None else None,
                    'longitude': float(data['lon']) if data.get('lon') is not None else None,
                    'timezone': str(data.get('timezone') or ''),
                    'source': 'ip-api',
                }
            if kind == 'ipinfo' and data.get('loc'):
                lat_s, lon_s = str(data['loc']).split(',', 1)
                return {
                    'country': str(data.get('country') or '').strip(),
                    'province': str(data.get('region') or '').strip(),
                    'city': str(data.get('city') or '').strip(),
                    'district': '',
                    'latitude': float(lat_s),
                    'longitude': float(lon_s),
                    'timezone': str(data.get('timezone') or ''),
                    'source': 'ipinfo',
                }
        except Exception:
            continue
    return None


def _compose_location_name(city, district='', province='', country=''):
    c = clean_city_query(city)
    d = str(district or '').strip()
    p = clean_city_query(province)
    if c and d and d != city:
        return f'{c} · {d}'
    if c:
        return c
    if p:
        return p
    return country or '未知位置'


def detect_location_and_weather(*, http_get=None, os_locator=None,
                                now_dt=None, timeout=4.5):
    """Detect local geolocation, resolve hemisphere season, and fetch live weather."""
    get_fn = http_get or _default_http_get
    loc_fn = os_locator or _default_os_locator
    dt = now_dt if now_dt is not None else _dt.datetime.now()
    updated_at = dt.strftime('%H:%M:%S')
    ts = time.time()

    os_coords = None
    ip_info = None
    with _futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='geo-probe') as pool:
        os_fut = pool.submit(loc_fn, timeout=min(1.5, timeout))
        ip_fut = pool.submit(_probe_ip_geo, http_get=get_fn, timeout=timeout)
        try:
            os_coords = os_fut.result(timeout=max(1.8, timeout + 0.5))
        except Exception:
            os_coords = None
        try:
            ip_info = ip_fut.result(timeout=max(2.0, timeout + 1.0))
        except Exception:
            ip_info = None

    lat = lon = None
    tz = ''
    city = province = district = country = ''
    loc_source = ''

    if ip_info:
        country = ip_info.get('country', '')
        province = ip_info.get('province', '')
        city = ip_info.get('city', '')
        district = ip_info.get('district', '')
        tz = ip_info.get('timezone', '')
        lat = ip_info.get('latitude')
        lon = ip_info.get('longitude')
        loc_source = ip_info.get('source', 'ip')

    if os_coords is not None:
        lat, lon = float(os_coords[0]), float(os_coords[1])
        loc_source = f'windows+{loc_source}' if loc_source else 'windows-location'

    if (lat is None or lon is None) and (city or province):
        geo = _geocode_city(city, http_get=get_fn, timeout=timeout)
        if geo is None and province:
            geo = _geocode_city(province, http_get=get_fn, timeout=timeout)
        if geo is not None:
            lat = geo['latitude']
            lon = geo['longitude']
            tz = tz or geo.get('timezone', '')

    season = resolve_season(dt, latitude=lat)
    location_name = _compose_location_name(city, district, province, country)

    if lat is None or lon is None:
        return {
            'ok': False,
            'status': 'offline',
            'location_name': '本机时区',
            'province': province,
            'city': city,
            'district': district,
            'country': country,
            'latitude': None,
            'longitude': None,
            'timezone': tz,
            'season': season,
            'weather': None,
            'weather_label': None,
            'wmo_code': None,
            'temperature_c': None,
            'apparent_c': None,
            'humidity': None,
            'wind_kmh': None,
            'is_day': None,
            'source': 'offline-clock',
            'updated_at': updated_at,
            'timestamp': ts,
            'error': '未检测到本机网络定位，已按本地时间匹配季节',
        }

    # Fetch live current weather from Open-Meteo
    wx_url = 'https://api.open-meteo.com/v1/forecast?' + urllib.parse.urlencode({
        'latitude': f'{lat:.4f}',
        'longitude': f'{lon:.4f}',
        'current': 'weather_code,temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,is_day',
        'timezone': 'auto',
    })
    try:
        raw = get_fn(wx_url, timeout=timeout, direct_only=False)
        payload = json.loads(raw.decode('utf-8', 'replace'))
        current = payload.get('current') or {}
        if 'weather_code' not in current:
            raise ValueError('Missing current.weather_code in weather response')
        wmo = int(current['weather_code'])
        is_day = bool(current.get('is_day', 1))
        weather_key, weather_label = map_wmo_to_weather(wmo, is_day=is_day)
        tz = str(payload.get('timezone') or tz or '')
        temp = current.get('temperature_2m')
        apparent = current.get('apparent_temperature')
        humidity = current.get('relative_humidity_2m')
        wind = current.get('wind_speed_10m')
        return {
            'ok': True,
            'status': 'synced',
            'location_name': location_name if location_name != '未知位置' else f'{format_latitude(lat)}',
            'province': province,
            'city': city,
            'district': district,
            'country': country,
            'latitude': lat,
            'longitude': lon,
            'timezone': tz,
            'season': season,
            'weather': weather_key,
            'weather_label': weather_label,
            'wmo_code': wmo,
            'temperature_c': float(temp) if temp is not None else None,
            'apparent_c': float(apparent) if apparent is not None else None,
            'humidity': int(round(humidity)) if humidity is not None else None,
            'wind_kmh': float(wind) if wind is not None else None,
            'is_day': is_day,
            'source': f'{loc_source}+open-meteo' if loc_source else 'open-meteo',
            'updated_at': updated_at,
            'timestamp': ts,
            'error': None,
        }
    except Exception as exc:
        return {
            'ok': False,
            'status': 'partial',
            'location_name': location_name,
            'province': province,
            'city': city,
            'district': district,
            'country': country,
            'latitude': lat,
            'longitude': lon,
            'timezone': tz,
            'season': season,
            'weather': None,
            'weather_label': None,
            'wmo_code': None,
            'temperature_c': None,
            'apparent_c': None,
            'humidity': None,
            'wind_kmh': None,
            'is_day': None,
            'source': loc_source or 'location-only',
            'updated_at': updated_at,
            'timestamp': ts,
            'error': f'天气获取失败：{exc}',
        }


def format_geo_summary(snapshot, *, auto_enabled=True, syncing=False):
    """Build concise, readable Chinese summary text for the Personalize geo bar."""
    if syncing and not snapshot:
        return '正在识别本机地理位置并获取实时季节与天气…'
    if not snapshot:
        if auto_enabled:
            return '等待定位同步 · 将根据本机实际地理位置自动匹配季节与天气'
        return '已开启手动模式 · 点击右侧「自动跟随」可按本机实际位置同步'

    season_key = normalize_season(snapshot.get('season'))
    season_short = SEASON_META[season_key]['short'] + '季'
    loc = snapshot.get('location_name') or '本机位置'
    lat_txt = format_latitude(snapshot.get('latitude'))
    loc_part = f'{loc}（{lat_txt}）' if lat_txt else loc

    if snapshot.get('ok') and snapshot.get('weather'):
        w_label = snapshot.get('weather_label') or ''
        temp = snapshot.get('temperature_c')
        temp_part = f' {temp:.1f}°C' if temp is not None else ''
        stamp = snapshot.get('updated_at') or ''
        tail = f' · 更新于 {stamp}' if stamp else ''
        prefix = '正在重新定位… · ' if syncing else ''
        return f'{prefix}{loc_part} · {season_short} · {w_label}{temp_part}{tail}'

    if snapshot.get('status') == 'partial':
        return f'{loc_part} · 已匹配{season_short}（天气服务暂不可用，保留当前天气）'

    return f'{loc_part} · 已按本地日期匹配{season_short}（网络不可用，暂保留当前天气）'


class GeoWeatherService:
    """Background daemon service polling local geolocation & weather without blocking UI."""

    def __init__(self, *, on_snapshot=None, fetcher=None,
                 interval=DEFAULT_REFRESH_SECONDS):
        self._on_snapshot = on_snapshot
        self._fetcher = fetcher or detect_location_and_weather
        self._interval = max(30.0, float(interval))
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._enabled = True
        self._force_next = False
        self._syncing = False
        self._snapshot = None
        self._last_fetch_mono = 0.0

    def snapshot(self):
        with self._lock:
            return dict(self._snapshot) if self._snapshot else None

    def is_syncing(self):
        with self._lock:
            return self._syncing

    def set_enabled(self, enabled):
        with self._lock:
            self._enabled = bool(enabled)
        if enabled:
            self._wake.set()

    def start(self, *, immediate=True):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if immediate:
                    self._force_next = True
                    self._wake.set()
                return
            self._stop.clear()
            if immediate:
                self._force_next = True
                self._wake.set()
            self._thread = threading.Thread(
                target=self._run, daemon=True, name='geo-weather-sync')
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def refresh_now(self):
        with self._lock:
            self._force_next = True
        if self._thread is None or not self._thread.is_alive():
            self.start(immediate=True)
        else:
            self._wake.set()

    def _run(self):
        while not self._stop.is_set():
            with self._lock:
                enabled = self._enabled
                force = self._force_next
                since = time.monotonic() - self._last_fetch_mono
                due = force or (enabled and (self._snapshot is None or since >= self._interval))
                if due:
                    self._force_next = False
                    self._syncing = True
            if due:
                snap = None
                try:
                    snap = self._fetcher()
                except Exception as exc:
                    snap = {
                        'ok': False,
                        'status': 'error',
                        'location_name': '本机时区',
                        'season': resolve_season(),
                        'weather': None,
                        'error': str(exc),
                        'updated_at': _dt.datetime.now().strftime('%H:%M:%S'),
                        'timestamp': time.time(),
                    }
                with self._lock:
                    self._snapshot = snap
                    self._last_fetch_mono = time.monotonic()
                    self._syncing = False
                if callable(self._on_snapshot):
                    try:
                        self._on_snapshot(dict(snap))
                    except Exception:
                        pass
            self._wake.wait(timeout=min(30.0, self._interval))
            self._wake.clear()
