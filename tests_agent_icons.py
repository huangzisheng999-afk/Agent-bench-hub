"""Tests for official agent icon catalog, install isolation, channels, and API/UI wiring."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

from fastapi.testclient import TestClient

DEMO = Path(__file__).resolve().parent
if str(DEMO) not in sys.path:
    sys.path.insert(0, str(DEMO))
if str(DEMO / 'app') not in sys.path:
    sys.path.insert(0, str(DEMO / 'app'))

import agent_icons as AI
import bench_core as BC
from backend_server import BenchBackendState, create_app

PNG_MAGIC = b'\x89PNG\r\n\x1a\n'


def test_catalog_covers_all_bench_agents_and_valid_assets():
    assert set(BC.AGENTS) <= set(AI.CATALOG)
    for key, meta in AI.CATALOG.items():
        desk = AI.asset(key, 'desktop')
        cli = AI.asset(key, 'cli')
        assert desk is not None and desk.startswith(PNG_MAGIC), key
        assert cli is not None and cli.startswith(PNG_MAGIC), key
        desk_file = AI.LIBRARY / meta['desktop']['file']
        assert hashlib.sha256(desk_file.read_bytes()).hexdigest() == meta['desktop']['sha256']
        if 'file' in meta['cli']:
            cli_file = AI.LIBRARY / meta['cli']['file']
            assert hashlib.sha256(cli_file.read_bytes()).hexdigest() == meta['cli']['sha256']
            assert cli != desk
        else:
            assert meta['cli'].get('fallback') == 'desktop'
            assert cli == desk


def test_installed_icons_channel_rules_and_isolation():
    icons = AI.InstalledIcons({
        'claude': (True, True),
        'pi': (False, True),
        'codex': (True, False),
        'codebuddy': (False, False),
    })
    assert set(icons.entries) == {'claude', 'pi', 'codex'}
    assert 'codebuddy' not in icons.entries

    # Both installed with distinct CLI mark
    assert icons.entries['claude']['distinct'] is True
    assert icons.read('claude', 'desktop') == AI.asset('claude', 'desktop')
    assert icons.read('claude', 'cli') == AI.asset('claude', 'cli')
    assert icons.read('claude', 'auto') == AI.asset('claude', 'desktop')

    # CLI-only installed: desktop must stay hidden (None), auto serves CLI mark
    assert icons.read('pi', 'desktop') is None
    assert icons.read('pi', 'cli') == AI.asset('pi', 'cli')
    assert icons.read('pi', 'auto') == AI.asset('pi', 'cli')

    # Desktop-only installed: cli must stay hidden (None), auto serves desktop mark
    assert icons.read('codex', 'desktop') == AI.asset('codex', 'desktop')
    assert icons.read('codex', 'cli') is None
    assert icons.read('codex', 'auto') == AI.asset('codex', 'desktop')

    # Uninstalled or unknown agents never return bytes
    assert icons.read('codebuddy', 'auto') is None
    assert icons.read('unknown-agent', 'auto') is None


def test_scan_never_leaks_uninstalled_and_handles_bundled_clis(tmp_path):
    empty_desks = {k: [tmp_path / 'none' / f'{k}.exe'] for k in AI.CATALOG}
    empty_cmds = {k: [tmp_path / 'none' / f'{k}-cmd.exe'] for k in AI.CATALOG}
    assert AI.scan(empty_desks, empty_cmds, lambda _: None, lambda _: False) == {}

    wb_exe = tmp_path / 'WorkBuddy' / 'WorkBuddy.exe'
    wb_exe.parent.mkdir(parents=True)
    wb_exe.write_bytes(b'exe')
    wb_cli = wb_exe.parent / 'versions/5.12.3/resources/app.asar.unpacked/cli/bin/codebuddy'
    wb_cli.parent.mkdir(parents=True)
    wb_cli.write_bytes(b'cli')

    oc_exe = tmp_path / 'OpenCode' / 'OpenCode.exe'
    oc_exe.parent.mkdir(parents=True)
    oc_exe.write_bytes(b'exe')
    oc_cli = oc_exe.parent / 'resources' / 'opencode-cli.exe'
    oc_cli.parent.mkdir(parents=True)
    oc_cli.write_bytes(b'cli')

    cb_cli = tmp_path / 'bin' / 'codebuddy.exe'
    cb_cli.parent.mkdir(parents=True)
    cb_cli.write_bytes(b'cli')

    # Even if a desktop exe is accidentally passed as a CLI candidate, p not in roots excludes it.
    solo_desk = tmp_path / 'Codex' / 'Codex.exe'
    solo_desk.parent.mkdir(parents=True)
    solo_desk.write_bytes(b'exe')

    desks = dict(empty_desks, workbuddy=[wb_exe], opencode=[oc_exe], codex=[solo_desk])
    cmds = dict(empty_cmds, codex=[solo_desk])
    detected = AI.scan(
        desks,
        cmds,
        lambda name: str(cb_cli) if name == 'codebuddy' else None,
        lambda _: False,
    )
    assert detected == {
        'codex': (True, False),
        'codebuddy': (False, True),
        'workbuddy': (True, True),
        'opencode': (True, True),
    }


def test_backend_icon_endpoints_and_rescan(monkeypatch):
    import ui_smoke as fx
    models = fx.models_fixture()
    detected = AI.synthetic(models)
    assert detected['workbuddy'] == (True, False)
    assert detected['codebuddy'] == (False, True)
    assert detected['pi'] == (True, True)

    state = BenchBackendState(
        use_live_host=False,
        initial_season='spring',
        initial_weather='clear-day',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    try:
        with TestClient(create_app(state)) as client:
            boot = client.get('/api/bootstrap').json()
            entries = boot['agentIcons']
            assert entries['pi']['distinct'] is True
            assert entries['claude']['distinct'] is True
            assert entries['workbuddy']['desktopLogo'] is True
            assert entries['workbuddy']['cliLogo'] is False
            assert entries['codebuddy']['desktopLogo'] is False
            assert entries['codebuddy']['cliLogo'] is True

            # Installed channel returns PNG with no-store cache control
            r_pi_cli = client.get('/api/agent-logo/pi.png?channel=cli')
            assert r_pi_cli.status_code == 200
            assert r_pi_cli.content == AI.asset('pi', 'cli')
            assert 'no-store' in r_pi_cli.headers.get('cache-control', '')

            r_pi_desk = client.get('/api/agent-logo/pi.png?channel=desktop')
            assert r_pi_desk.status_code == 200
            assert r_pi_desk.content == AI.asset('pi', 'desktop')

            # Uninstalled channel must 404 even though catalog has the brand asset
            assert client.get('/api/agent-logo/workbuddy.png?channel=cli').status_code == 404
            assert client.get('/api/agent-logo/codebuddy.png?channel=desktop').status_code == 404
            assert client.get('/api/agent-logo/codebuddy.png?channel=auto').status_code == 200
            assert client.get('/api/agent-logo/not-a-brand.png').status_code == 404
    finally:
        state.stop()

    # Live rescan picks up newly installed client without restart
    import live_agents as LA

    class StubLive:
        def __init__(self, *, adapters, on_refresh):
            assert adapters and callable(on_refresh)
            self._snap = fx.live_fixture()
        def start(self): pass
        def stop(self): pass
        def refresh_once(self): pass
        def snapshot(self): return self._snap

    monkeypatch.setattr('agent_registry.refresh_registry', lambda scan_host: {})
    monkeypatch.setattr(LA, 'LiveAgentService', StubLive)
    monkeypatch.setattr(BC, 'model_snapshot', lambda a, with_hash=False: {'agent': a})

    live_state_map = {}
    monkeypatch.setattr(AI, 'detect', lambda _core: dict(live_state_map))
    live_state = BenchBackendState(
        use_live_host=True,
        initial_season='spring',
        initial_weather='clear-day',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=False,
    )
    try:
        with TestClient(create_app(live_state)) as client:
            assert client.get('/api/agent-logo/codex.png').status_code == 404
            live_state_map['codex'] = (False, True)
            rescanned = client.get('/api/agent-icons').json()
            assert rescanned['codex']['cliLogo'] is True
            assert rescanned['codex']['desktopLogo'] is False
            assert client.get('/api/agent-logo/codex.png?channel=cli').status_code == 200
            assert client.get('/api/agent-logo/codex.png?channel=desktop').status_code == 404
    finally:
        live_state.stop()


def test_frontend_icon_wiring_contract():
    html = (DEMO / 'web/index.html').read_text('utf8')
    assert html.index('agent-icons.css') > 0
    assert html.index('agent-icons.js') < html.index('ui-select.js') < html.index('app.js')

    icons_js = (DEMO / 'web/agent-icons.js').read_text('utf8')
    assert 'fp-cli-select' in icons_js
    assert 'fp-id-cli-select' in icons_js
    assert 'fp-desk-client' in icons_js
    assert 'scope-select' in icons_js

    collab_js = (DEMO / 'web/collaboration.js').read_text('utf8')
    assert "window.BenchIcons.image(product.key,'cli','collab-product')" in collab_js
    assert "window.BenchIcons.image(product.key,'auto','collab-product')" in collab_js
