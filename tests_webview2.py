"""Tests for the isolated WebView2 + Python FastAPI Qoder GPU Shell Demo."""
from __future__ import annotations

from pathlib import Path
import sys

from fastapi.testclient import TestClient

DEMO = Path(__file__).resolve().parent
if str(DEMO) not in sys.path:
    sys.path.insert(0, str(DEMO))

from backend_server import BenchBackendState, create_app


def test_webview2_backend_bootstrap_pages_refresh_and_theme_matrix():
    state = BenchBackendState(
        use_live_host=False,
        initial_season='spring',
        initial_weather='snowy',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    api = create_app(state)
    try:
        with TestClient(api) as client:
            r = client.get('/api/bootstrap')
            assert r.status_code == 200
            boot = r.json()
            assert boot['season'] == 'spring'
            assert boot['weather'] == 'snowy'
            assert set(boot['themes'].keys()) == {'spring', 'summer', 'autumn', 'winter'}
            for season_map in boot['themes'].values():
                assert set(season_map.keys()) == {'clear-day', 'cloudy', 'rainy', 'snowy'}

            # Monitor fixture has real Antigravity session & 120k cached tokens
            mon = boot['monitor']
            assert mon['view']['agent_name'] == 'Antigravity'
            assert mon['view']['tokens']['cached'] == 120000
            assert mon['useLiveHost'] is False
            assert mon['lastEventClock']
            # speedSeries uses view.speed.series rather than static dummy history
            assert mon['speedSeries'] == [round(pt[1], 2) for pt in mon['view']['speed']['series']]
            # ctxSeries tracks real session ratio without fake pre-history
            assert mon['ctxSeries'] == [round(mon['view']['tokens']['context_ratio'] * 100.0, 2)]

            # Agent Monitor default scope (desktop:all) surfaces demo sessions & detail endpoint works
            am = boot['agentMonitor']
            assert len(am['rows']) == 10
            first_key = am['rows'][0]['key']
            det = client.get(f'/api/task-detail/{first_key}')
            assert det.status_code == 200
            assert det.json().get('run_id') or det.json().get('id') or det.json().get('session_id')

            # Live Monitor session switcher keeps all running non-ended sessions (including error/stalled)
            assert [s['agent'] for s in mon['sessions']] == ['antigravity', 'antigravity', 'antigravity']
            assert len(mon['sessions']) == 3
            assert mon['excludedCounts'] == {'ended': 2, 'abnormal': 0}

            codex_mon = client.get('/api/monitor?source=codex').json()
            assert [s['agent'] for s in codex_mon['sessions']] == ['codex', 'codex']

            # Agent with only ended/no running sessions shows empty view in Live Monitor
            claude_mon = client.get('/api/monitor?source=claude').json()
            assert claude_mon['view'] is None
            assert claude_mon['sessions'] == []
            assert claude_mon['excludedCounts'] == {'ended': 1, 'abnormal': 0}

            # Agent Monitor desktop scope surfaces ended and abnormal sessions
            am_desk = client.get('/api/agent-monitor?scope=desktop:all&range=24h').json()
            status_keys = {opt['key']: opt['count'] for opt in am_desk['statusOptions']}
            assert status_keys['running'] == 7
            assert status_keys['completed'] == 2
            assert status_keys['failed'] == 1
            assert any(r['id'] == 'demo-agy-0003' and r['status_group'] == 'completed' for r in am_desk['rows'])
            assert any(r['id'] == 'demo-agy-0004' and r['status_group'] == 'failed' for r in am_desk['rows'])
            assert any(r['id'] == 'demo-claude-0001' and r['status_group'] == 'completed' for r in am_desk['rows'])

            # Restore auto monitor source
            client.get('/api/monitor?source=auto')

            # Models page has all 13 agents
            assert len(boot['models']['cards']) == 13

            # Theme switch updates state cleanly without widget destruction
            tr = client.post('/api/theme', json={'season': 'autumn', 'weather': 'clear-day', 'autoSync': False})
            assert tr.status_code == 200
            assert tr.json()['season'] == 'autumn'
            assert tr.json()['weather'] == 'clear-day'

            # Single-flight manual refresh coalesces concurrent calls
            r1 = client.post('/api/refresh').json()
            r2 = client.post('/api/refresh').json()
            assert r1['coalesced'] is False
            assert r2['coalesced'] is True

            # Frontend static assets and logo endpoint serve cleanly
            index_resp = client.get('/')
            assert index_resp.status_code == 200
            html = index_resp.text
            assert 'topbar-theme-chip' in html
            assert 'window-controls' in html
            assert 'data-window-drag="true"' in html
            assert 'GPU 合成 · 零闪切' not in html
            assert 'WebView2 GPU Shell' not in html

            styles_css = client.get('/static/styles.css')
            assert styles_css.status_code == 200
            assert 'flex-wrap: wrap;' in styles_css.text
            assert client.get('/static/gauges.js').status_code == 200
            app_js = client.get('/static/app.js')
            assert app_js.status_code == 200
            assert 'bindWindowChrome' in app_js.text
            assert 'ResizeObserver' in app_js.text
            assert 'scrollIntoView' not in app_js.text
            assert 'WebView2 GPU' not in app_js.text
            assert 'by_category' in app_js.text
            assert 'status_text' in app_js.text
            assert 'topbar-run-text' in app_js.text
            assert '00:06 前' not in app_js.text
    finally:
        state.stop()


def test_installed_mode_starts_clean_without_demo_fixtures(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'clean-home'))
    state = BenchBackendState(installed=True, auto_weather=False, allow_geo_sync=False)
    try:
        assert state.installed is True
        assert state.use_live_host is False
        assert state.is_capture is False
        assert state.auto_weather is False and state.allow_geo_sync is False
        assert state.fx is None
        assert state.runs == [] and state.models == {}
        assert not state.icons.entries
        assert state.fingerprint_engine.list_probe_runs() == []
        assert state.fingerprint_engine.list_probe_baselines() == []
        assert state.model_identifier.build_payload()['runs'] == []
        with TestClient(create_app(state), base_url='http://127.0.0.1:61234') as client:
            boot = client.get('/api/bootstrap').json()
            assert boot['installed'] is True
            assert boot['useLiveHost'] is False
            assert boot['autoWeather'] is False and boot['allowGeoSync'] is False
            assert boot['monitor']['view'] is None
            assert boot['monitor']['sessions'] == []
            assert boot['monitor']['demoState'] == 'normal'
            assert boot['agentMonitor']['rows'] == []
            assert len(boot['models']['cards']) == 13
            assert not any(card['installed'] or card['hasLogo'] for card in boot['models']['cards'])
            fp = boot['fingerprint']
            assert fp['isDemo'] is False
            assert fp['installed'] is True
            assert fp['probeRuns'] == [] and fp['probeBaselines'] == []
            assert fp['summary']['identRuns'] == 0
            assert fp['summary']['mismatchCount'] == 0
            fp_headers = {'X-Bench-Fingerprint': '1'}
            assert client.post('/api/fingerprint/probe', headers=fp_headers,
                               json={'mode': 'cli'}).status_code == 422
            assert client.post('/api/fingerprint/identify', headers=fp_headers,
                               json={'mode': 'cli'}).status_code == 422
            for desktop_path, desktop_body in (
                ('/api/fingerprint/desktop/reset', {}),
                ('/api/fingerprint/desktop/harvest', {'client': 'antigravity'}),
                ('/api/fingerprint/desktop/paste', {'text': 'sample paste'}),
                ('/api/fingerprint/desktop/score', {}),
            ):
                r = client.post(desktop_path, headers=fp_headers, json=desktop_body)
                assert r.status_code == 422, (desktop_path, r.text)
                assert '安装版离线模式不执行指纹桌面回采' in r.json()['detail']
            fp_after = client.get('/api/bootstrap').json()['fingerprint']
            assert fp_after['probeRuns'] == [] and fp_after['probeBaselines'] == []
            assert fp_after['summary']['identRuns'] == 0
            assert fp_after['summary']['mismatchCount'] == 0
            assert state.desktop_harvest.snapshot()['roundsHarvested'] == 0
            assert client.get('/api/hub/catalog').status_code == 404
            assert client.get('/api/collaboration').status_code == 404
            fp_js = client.get('/static/fingerprint.js').text
            assert '安装版离线不可回采' in fp_js
            assert '安装版离线 · 桌面回采不可用' in fp_js
            assert client.post('/api/demo/state', json={'state': 'toggle_codex'}).json()['view'] is None
            assert client.post('/api/demo/state', json={'state': 'degraded'}).json()['demoState'] == 'normal'
    finally:
        state.stop()


def test_live_refresh_broadcasts_agent_monitor_and_antigravity_accuracy():
    state = BenchBackendState(
        use_live_host=False,
        initial_season='spring',
        initial_weather='snowy',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    sent = []
    state.broadcast = sent.append
    try:
        state._on_live_refresh(42)
        assert len(sent) == 1
        msg = sent[0]
        assert msg['type'] == 'snapshot'
        assert 'monitor' in msg
        assert 'agentMonitor' in msg
        assert 'models' in msg
    finally:
        state.stop()


def test_live_host_mode_defaults_agent_monitor_to_desktop_scope(monkeypatch):
    import live_agents as LA
    import ui_smoke as fx

    class StubLiveService:
        def __init__(self, *, adapters, on_refresh):
            assert adapters and callable(on_refresh)
            self._snap = fx.live_fixture()
        def start(self):
            pass
        def stop(self):
            pass
        def refresh_once(self):
            pass
        def snapshot(self):
            return self._snap

    monkeypatch.setattr('agent_registry.refresh_registry', lambda scan_host: {})
    monkeypatch.setattr(LA, 'LiveAgentService', StubLiveService)
    monkeypatch.setattr('backend_server.agent_icons.detect', lambda *a: {})
    import bench_core as BC
    monkeypatch.setattr(BC, 'model_snapshot', lambda a, with_hash=False: {'agent': a})

    state = BenchBackendState(
        use_live_host=True,
        initial_season='spring',
        initial_weather='snowy',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=False,
    )
    try:
        assert state.use_live_host is True
        assert state.agent_scope == 'desktop:all'
        am = state.build_agent_monitor_payload()
        assert am['scope'] == 'desktop:all'
        assert any(r['status_group'] == 'completed' for r in am['rows'])
        assert any(r['status_group'] == 'failed' for r in am['rows'])
    finally:
        state.stop()


def test_pythonw_shortcut_launch_smoke():
    import subprocess
    pyw = Path(sys.executable).with_name('pythonw.exe')
    exe = str(pyw) if pyw.is_file() else sys.executable
    res = subprocess.run(
        [exe, '-X', 'utf8', str(DEMO / 'run_demo.py'), '--smoke'],
        cwd=str(DEMO),
        timeout=15,
    )
    assert res.returncode == 0


def test_frontend_audit_fixes_contract():
    state = BenchBackendState(
        use_live_host=False,
        initial_season='winter',
        initial_weather='cloudy',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    api = create_app(state)
    try:
        with TestClient(api) as client:
            boot = client.get('/api/bootstrap').json()
            assert isinstance(boot.get('logoAgents'), list)
            for card in boot['models']['cards']:
                assert 'hasLogo' in card
                if card['hasLogo']:
                    assert client.get(f"/api/agent-logo/{card['agent']}.png").status_code == 200
                else:
                    assert client.get(f"/api/agent-logo/{card['agent']}.png").status_code == 404

            app_js = client.get('/static/app.js').text
            assert 'function escHtml(' in app_js
            assert 'setSlidingRailActive' in app_js
            assert 'aria-sort' in app_js
            assert 'needsAnimLoop' in app_js
            assert 'wsHasOpened' in app_js

            css = client.get('/static/styles.css').text
            assert 'scrollbar-gutter: stable;' in css
            assert '.scroll-fade-y' in css

            gauges_js = client.get('/static/gauges.js').text
            # Replaces the previous fixed winter-blue cloud & accent-ink assertions.
            import re
            assert not re.search(r'#[0-9a-fA-F]{6}',gauges_js)
            assert 'fx.ice' in gauges_js and 'BenchInstruments.draw' in gauges_js
            assert len({m['cloudy']['fx']['cloud'] for m in boot['themes'].values()})==4
            assert len({m['snowy']['gaugePrimary'] for m in boot['themes'].values()})==4
            assert boot['monitor']['view']['speed']['tps']==boot['monitor']['speedSeries'][-1]
            assert client.post('/api/geo/sync').status_code==403
            assert client.post('/api/action/open-config/codex').status_code==403
    finally:
        state.stop()


def test_run_demo_defaults_to_live_and_supports_demo_flag():
    import subprocess
    res = subprocess.run(
        [sys.executable, '-X', 'utf8', str(DEMO / 'run_demo.py'), '--help'],
        cwd=str(DEMO), capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 0
    assert '--live' in res.stdout and '--demo' in res.stdout and '--installed' in res.stdout
    src = (DEMO / 'run_demo.py').read_text(encoding='utf-8')
    assert 'use_live_host = not (args.demo or args.capture or args.smoke)' in src


def test_demo_and_live_startup_work_without_tkinter_embedded_python():
    """Embedded Python 3.14 x64 does not ship tkinter; portable --demo and --live must not fail."""
    import subprocess
    code = (
        "import sys\n"
        "sys.modules['tkinter'] = None\n"
        f"sys.path.insert(0, {str(DEMO)!r})\n"
        f"sys.path.insert(0, {str(DEMO / 'app' / 'tests')!r})\n"
        f"sys.path.insert(0, {str(DEMO / 'app')!r})\n"
        "import ui_smoke as fx\n"
        "assert hasattr(fx, 'build_fixture') and hasattr(fx, 'live_fixture')\n"
        "from backend_server import BenchBackendState\n"
        "s = BenchBackendState(use_live_host=False, initial_season='winter', "
        "initial_weather='snowy', auto_weather=False, allow_geo_sync=False, installed=False)\n"
        "try:\n"
        "    assert s.build_monitor_payload()['view'] is not None\n"
        "finally:\n"
        "    s.stop()\n"
        "print('NO_TKINTER_OK')\n"
    )
    res = subprocess.run(
        [sys.executable, '-B', '-X', 'utf8', '-c', code],
        cwd=str(DEMO), capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 0, res.stdout + '\n' + res.stderr
    assert 'NO_TKINTER_OK' in res.stdout



