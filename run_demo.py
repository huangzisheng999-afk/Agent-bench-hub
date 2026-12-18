"""Run Agent Bench locally in a browser or a native WebView2 window."""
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


def _wait_server(port: int, timeout_s: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_s
    url = f'http://127.0.0.1:{port}/api/ready'
    while time.monotonic() < deadline:
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=0.5) as resp:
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


def main():
    _ensure_stdio()
    parser = argparse.ArgumentParser(description='Agent Bench · Local Agent Monitor')
    parser.add_argument('--weather', choices=('sunny', 'cloudy', 'rainy', 'foggy', 'thunderstorm', 'snowy'),
                        default=None, help='Pin initial weather mode (disables auto geo weather)')
    parser.add_argument('--season', choices=('spring', 'summer', 'autumn', 'winter'),
                        default=None, help='Pin initial season')
    source_mode = parser.add_mutually_exclusive_group()
    source_mode.add_argument('--live', action='store_true',
                             help='Enable local agent discovery and active API probes')
    source_mode.add_argument('--demo', action='store_true',
                             help='Offline: synthetic isolated demo fixtures, no weather requests or preferences')
    parser.add_argument('--superagent-config', type=Path,
                        help='Read-only Superagent config for interactive live mode')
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
    parser.add_argument('--geo', action='store_true', help='Allow optional IP weather lookup in live mode')
    args = parser.parse_args()
    if args.capture and args.browser:
        parser.error('--capture requires the native WebView2 host')
    if args.superagent_config and not args.live:
        parser.error('--superagent-config requires --live')

    if not HOST_EXE.is_file() and not (args.smoke or args.browser or args.capture):
        args.browser = True

    with TemporaryDirectory(prefix='agent-bench-webview2-demo-', ignore_cleanup_errors=True) as tmp_root:
        tmp_path = Path(tmp_root)
        home_dir = tmp_path / 'bench-home'
        wv_userdata = tmp_path / 'webview2-userdata'
        home_dir.mkdir(parents=True, exist_ok=True)
        wv_userdata.mkdir(parents=True, exist_ok=True)
        os.environ['AGENT_BENCH_HOME'] = str(home_dir)

        sys.path[:0] = [str(DEMO), str(APP)]
        from backend_server import BenchBackendState, create_app
        from geo_weather import resolve_season
        import uvicorn

        weather_map = {
            'sunny': 'clear-day', 'cloudy': 'cloudy', 'rainy': 'rainy',
            'foggy': 'foggy', 'thunderstorm': 'thunderstorm', 'snowy': 'snowy',
        }
        initial_weather = weather_map.get(args.weather, 'snowy')
        initial_season = args.season or ('spring' if (args.capture or args.weather) else resolve_season())
        use_live_host = args.live and not (args.capture or args.smoke)
        interactive = use_live_host and not (args.weather or args.season)
        pref = DEMO / 'appearance.json'
        auto_weather = False
        if interactive and pref.is_file():
            import json
            try:
                saved = json.loads(pref.read_text('utf8'))
                if saved['season'] in ('spring','summer','autumn','winter') and saved['weather'] in weather_map.values():
                    initial_season,initial_weather = saved['season'],saved['weather']
                    auto_weather = saved['auto'] is True
            except (OSError,ValueError,KeyError,TypeError):
                pass
        state = BenchBackendState(
            use_live_host=use_live_host,
            initial_season=initial_season,
            initial_weather=initial_weather,
            auto_weather=auto_weather and args.geo,
            allow_geo_sync=interactive and args.geo,
            is_capture=args.capture,
            superagent_config=args.superagent_config,
        )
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
                import webbrowser
                url = f'http://127.0.0.1:{port}/'
                print(f'Agent Bench: {url}  (Ctrl+C to stop)', flush=True)
                if os.environ.get('AGENT_BENCH_NO_BROWSER', '').strip().lower() not in ('1', 'true', 'yes', 'on'):
                    webbrowser.open(url)
                try:
                    while thread.is_alive():
                        thread.join(timeout=0.5)
                except KeyboardInterrupt:
                    pass
                return

            initial_bg = state._theme_matrix[state.season][state.weather]['bg']
            cmd = [
                str(HOST_EXE),
                '--url', f'http://127.0.0.1:{port}/',
                '--userdata', str(wv_userdata),
                '--title', 'Agent Runtime Monitor',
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
    main()
