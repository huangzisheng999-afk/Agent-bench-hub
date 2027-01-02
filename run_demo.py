"""Isolated Windows WebView2 + Python FastAPI Demo of Agent Runtime Monitor (Qoder GPU Shell)."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import urllib.request

DEMO = Path(__file__).resolve().parent
APP = DEMO / 'app'
HOST_EXE = DEMO / 'host' / 'BenchWebViewHost.exe'


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def _wait_server(port: int, timeout_s: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_s
    url = f'http://127.0.0.1:{port}/api/ready'
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.05)
    return False


def _ensure_stdio():
    """Ensure sys.stdout/sys.stderr are valid streams when launched under pythonw.exe."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w', encoding='utf-8')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w', encoding='utf-8')


def read_appearance(path, season, weather):
    import json
    from geo_weather import RAIN_LEVELS, normalize_weather
    try:
        saved = json.loads(path.read_text('utf8')) if path else {}
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    if saved.get('season') in ('spring', 'summer', 'autumn', 'winter'):
        season = saved['season']
    variant, level = saved.get('cloudVariant'), saved.get('rainIntensity')
    return (season, normalize_weather(saved.get('weather', weather)), saved.get('auto') is True,
            variant if variant in ('a', 'b', 'c') else 'c',
            level if level in RAIN_LEVELS else 'moderate')


def read_snow_christmas(path) -> bool:
    import json
    try:
        saved = json.loads(path.read_text('utf8')) if path else {}
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        return True
    return saved.get('snowChristmas') is not False


def _resolve_port() -> int:
    configured = os.environ.get('AGENT_BENCH_PORT', '').strip()
    if not configured:
        return _pick_free_port()
    try:
        port = int(configured)
    except ValueError as exc:
        raise SystemExit(f'AGENT_BENCH_PORT must be an integer, got {configured!r}') from exc
    if not 1 <= port <= 65535:
        raise SystemExit('AGENT_BENCH_PORT must be between 1 and 65535')
    return port


def main():
    _ensure_stdio()
    parser = argparse.ArgumentParser(description='Agent Bench · WebView2 Qoder GPU Shell (Isolated Demo)')
    parser.add_argument('--weather', choices=('clear-day', 'sunny', 'cloudy', 'rainy', 'snowy'),
                        default=None, help='Pin initial weather mode (disables auto geo weather)')
    parser.add_argument('--season', choices=('spring', 'summer', 'autumn', 'winter'),
                        default=None, help='Pin initial season')
    source_mode = parser.add_mutually_exclusive_group()
    source_mode.add_argument('--live', action='store_true',
                             help='Observe live local host agents (read-only; explicit opt-in)')
    source_mode.add_argument('--demo', action='store_true',
                             help='Offline: synthetic isolated demo fixtures, no weather requests or preferences')
    source_mode.add_argument('--installed', action='store_true',
                             help='Installed desktop app startup: clean user data (no demo fixtures) with live local host detection')
    parser.add_argument('--capture-width', type=int, default=1480)
    parser.add_argument('--capture-height', type=int, default=950)
    parser.add_argument('--capture', action='store_true',
                        help='Capture native WebView2 GPU screenshots into evidence/ and exit')
    parser.add_argument('--capture-pages', default='',
                        help='Comma-separated capture targets (e.g. monitor,agent,agent-drawer,models,personalize)')
    parser.add_argument('--evidence-dir', type=Path, default=DEMO / 'evidence')
    parser.add_argument('--devtools', action='store_true', help='Enable WebView2 DevTools')
    parser.add_argument('--smoke', action='store_true', help='Start backend, verify API health, and exit')
    parser.add_argument('--browser', action='store_true', help='Use the default browser instead of WebView2')
    args = parser.parse_args()
    if args.capture and args.browser:
        parser.error('--capture requires the native WebView2 host')
    if not args.live and not args.installed:
        args.demo = True
        args.weather = args.weather or 'snowy'
        args.season = args.season or 'winter'

    if not HOST_EXE.is_file() and not (args.smoke or args.browser or args.capture):
        args.browser = True
    if not HOST_EXE.is_file() and not (args.smoke or args.browser):
        raise FileNotFoundError(f'Missing native WebView2 host executable: {HOST_EXE}')

    with TemporaryDirectory(prefix='agent-bench-webview2-demo-', ignore_cleanup_errors=True) as tmp_root:
        tmp_path = Path(tmp_root)
        home_dir = tmp_path / 'bench-home'
        wv_userdata = tmp_path / 'webview2-userdata'
        home_dir.mkdir(parents=True, exist_ok=True)
        wv_userdata.mkdir(parents=True, exist_ok=True)
        # Bind the real home before importing any module with path constants.
        # Only demo/smoke/capture and the WebView profile are disposable.
        use_live_host = not (args.demo or args.capture or args.smoke)
        if use_live_host:
            import installer_support
            home_dir = installer_support.user_home()
            installer_support.prepare_user_data(DEMO, home_dir, installed=args.installed)
        os.environ['AGENT_BENCH_HOME'] = str(home_dir)

        sys.path[:0] = [str(DEMO), str(APP / 'tests'), str(APP)]
        from backend_server import BenchBackendState, create_app
        import uvicorn

        weather_map = {
            'sunny': 'clear-day', 'clear-day': 'clear-day', 'cloudy': 'cloudy', 'rainy': 'rainy',
            'snowy': 'snowy',
        }
        initial_weather = weather_map.get(args.weather, 'clear-day' if args.capture else 'snowy')
        initial_season = args.season or ('spring' if (args.capture or args.weather) else 'winter')
        # A source checkout retains its own provider configuration. Packaged
        # settings must survive uninstall/reinstall outside the application.
        settings_dir = home_dir / 'data' if args.installed else DEMO
        if use_live_host:
            if not os.environ.get('AGENT_BENCH_PROVIDERS_FILE', '').strip():
                os.environ['AGENT_BENCH_PROVIDERS_FILE'] = str(settings_dir / 'custom_providers.json')
        interactive = not (args.capture or args.demo or args.smoke or args.weather or args.season)
        pref = settings_dir / 'appearance.json'
        initial_season, initial_weather, auto_weather, cloud_variant, rain_intensity = read_appearance(
            pref if interactive else None, initial_season, initial_weather)
        state = BenchBackendState(
            use_live_host=use_live_host,
            initial_season=initial_season,
            initial_weather=initial_weather,
            auto_weather=auto_weather,
            allow_geo_sync=interactive,
            is_capture=args.capture,
            is_smoke=args.smoke,
            installed=args.installed,
            live_home=home_dir if use_live_host else None,
        )
        state.cloud_variant = cloud_variant
        state.rain_intensity = rain_intensity
        state.snow_christmas = read_snow_christmas(pref if interactive else None)
        if interactive: state.preference = pref
        if args.capture and 'fingerprint-six' in args.capture_pages:
            first = None
            for scenario in ('ds1214_match', 'ds1214_triple'):
                first = state.model_identifier.run_identification(
                    dict(engine='dubias',mode='http',sixChecks=True,simScenario=scenario,
                         pairRunId=first['id'] if first else None),allow_network=False)
        api = create_app(state)
        port = _resolve_port()
        config = uvicorn.Config(
            api, host='127.0.0.1', port=port,
            log_level='error', log_config=None, use_colors=False, access_log=False,
        )
        server = uvicorn.Server(config)
        # Selector loop also handles WebView2 closing an in-flight local socket.
        def serve():
            asyncio.run(server.serve(),loop_factory=asyncio.SelectorEventLoop)
        thread = threading.Thread(target=serve, daemon=True, name='bench-webview2-api')
        thread.start()

        try:
            if not _wait_server(port):
                raise RuntimeError('Local Bench WebView2 backend failed to start')
            if args.smoke:
                print(f'SMOKE_OK port={port} season={state.season} weather={state.weather}')
                return

            if args.browser:
                url = f'http://127.0.0.1:{port}/'
                if os.environ.get('AGENT_BENCH_NO_BROWSER', '').strip() != '1':
                    import webbrowser
                    webbrowser.open(url)
                print(f'Agent Bench running at {url} (Ctrl+C to stop)', flush=True)
                try:
                    while thread.is_alive():
                        time.sleep(0.25)
                except KeyboardInterrupt:
                    pass
                return

            _xmas_bg = {
                'winter': '#f1f5f2', 'spring': '#f3f7f1', 'summer': '#eef6f5', 'autumn': '#f7f3ed',
            }
            initial_bg = (
                _xmas_bg.get(state.season, '#f1f5f2')
                if state.weather == 'snowy' and state.snow_christmas
                else state._theme_matrix[state.season][state.weather]['bg']
            )
            cmd = [
                str(HOST_EXE),
                '--url', f'http://127.0.0.1:{port}/',
                '--userdata', str(wv_userdata),
                '--title', 'Agent Runtime Monitor',
                '--icon', str(APP / 'agent-bench.ico'),
                '--bg', initial_bg,
                '--width', str(args.capture_width if args.capture else 1480),
                '--height', str(args.capture_height if args.capture else 950),
            ]
            if args.devtools:
                cmd.append('--devtools')
            if args.capture:
                args.evidence_dir.mkdir(parents=True, exist_ok=True)
                cmd.extend(['--capture-dir', str(args.evidence_dir)])
                if args.capture_pages:
                    cmd.extend(['--capture-pages', args.capture_pages])

            proc = subprocess.run(cmd)
            if proc.returncode != 0:
                sys.exit(proc.returncode)
        finally:
            server.should_exit = True
            state.stop()
            thread.join(timeout=2.0)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        if sys.executable.lower().endswith('pythonw.exe'):
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f'启动失败：{exc}\n请先运行 setup.cmd，检查 Python 3.14 x64 和 WebView2。', 'Agent Bench', 16)
        raise
