"""Installer packaging, download entry, and desktop shortcut coverage."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_server import BenchBackendState, create_app  # noqa: E402
import installer_support  # noqa: E402
from version import APP_NAME, APP_VERSION, RELEASE_REPO, PYTHON_REQUIREMENT  # noqa: E402


def _make_state() -> BenchBackendState:
    return BenchBackendState(
        use_live_host=False,
        initial_season='spring',
        initial_weather='snowy',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )


def _make_live_state(monkeypatch, tmp_path: Path, *, installed: bool = True) -> BenchBackendState:
    import agent_registry as AR
    import live_agents as LA

    class _StubLive:
        def __init__(self, *, adapters, on_refresh):
            self._snapshot = {'generated_at': time.time(), 'sources': [], 'agents': [], 'events': [], 'totals': {}}
        def set_ctx_store(self, _store): pass
        def sync_adapters(self, _adapters): pass
        def start(self): pass
        def stop(self): pass
        def refresh_once(self): pass
        def snapshot(self): return self._snapshot

    monkeypatch.setattr(AR, 'refresh_registry', lambda scan_host=True, **kw: {})
    monkeypatch.setattr(LA, 'LiveAgentService', _StubLive)
    return BenchBackendState(
        use_live_host=True,
        installed=installed,
        initial_season='spring',
        initial_weather='snowy',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=False,
        is_smoke=False,
        live_home=tmp_path / 'live-home',
    )


def test_installer_metadata_and_download_endpoint(tmp_path, monkeypatch):
    monkeypatch.delenv('AGENT_BENCH_INSTALLER', raising=False)
    monkeypatch.setenv('AGENT_BENCH_DESKTOP_DIR', str(tmp_path / 'desktop'))
    state = _make_live_state(monkeypatch, tmp_path, installed=True)
    state.install_root = tmp_path
    artifact = tmp_path / 'dist' / f'AgentBench-Setup-{APP_VERSION}-win-x64.exe'
    artifact.parent.mkdir(parents=True)
    payload = b'fake-installer-payload-for-tests'
    artifact.write_bytes(payload)
    try:
        with TestClient(create_app(state)) as client:
            meta = client.get('/api/installer')
            assert meta.status_code == 200
            data = meta.json()
            assert data['ok'] is True
            assert data['appName'] == APP_NAME
            assert data['version'] == APP_VERSION
            assert data['assetName'] == artifact.name
            assert data['localArtifact'] is True
            assert data['artifactName'] == artifact.name
            assert data['sizeBytes'] == len(payload)
            assert data['sha256'] == hashlib.sha256(payload).hexdigest()
            assert data['releaseUrl'] == f'https://github.com/{RELEASE_REPO}/releases/latest'
            assert data['downloadUrl'] == '/api/installer/download'
            assert data['pythonRequirement'] == PYTHON_REQUIREMENT
            assert data['desktopShortcut']['supported'] is True
            assert data['desktopShortcut']['path'] == str(tmp_path / 'desktop' / 'Agent Bench.lnk')
            assert data['desktopShortcut']['exists'] is False

            download = client.get('/api/installer/download')
            assert download.status_code == 200
            assert download.content == payload
            assert download.headers['content-type'] == 'application/octet-stream'
            assert 'attachment' in download.headers['content-disposition']
            assert artifact.name in download.headers['content-disposition']

            artifact.unlink()
            missing = client.get('/api/installer/download', follow_redirects=False)
            assert missing.status_code == 302
            assert missing.headers['location'] == data['releaseUrl']

            opened = []
            monkeypatch.setattr(installer_support.webbrowser, 'open',
                                lambda url: opened.append(url) or True)
            release = client.post('/api/action/open-installer-release')
            assert release.status_code == 200
            assert release.json() == {'ok': True, 'url': data['releaseUrl']}
            assert opened == [data['releaseUrl']]
    finally:
        state.stop()


@pytest.mark.parametrize('failure', ['false', 'exception'])
def test_installer_release_browser_failure_reports_real_download_link(
        tmp_path, monkeypatch, failure):
    monkeypatch.delenv('AGENT_BENCH_INSTALLER', raising=False)
    state = _make_live_state(monkeypatch, tmp_path, installed=True)
    state.install_root = tmp_path
    release_url = f'https://github.com/{RELEASE_REPO}/releases/latest'

    def fake_open(url):
        if failure == 'false':
            return False
        raise RuntimeError('no browser available')

    monkeypatch.setattr(installer_support.webbrowser, 'open', fake_open)
    try:
        with TestClient(create_app(state)) as client:
            response = client.post('/api/action/open-installer-release')
            assert response.status_code == 502
            data = response.json()
            assert data['ok'] is False
            assert data['url'] == release_url
            assert data['downloadUrl'] == '/api/installer/download'
            assert data['error']
            download = client.get('/api/installer/download', follow_redirects=False)
            assert download.status_code == 302
            assert download.headers['location'] == release_url
            html = client.get('/').text
            assert 'id="installer-fallback-link"' in html
            app_js = client.get('/static/app.js').text
            assert 'installer-fallback-link' in app_js
            assert 'data.downloadUrl' in app_js
    finally:
        state.stop()


def test_desktop_shortcut_endpoint_creates_verified_shortcut(tmp_path, monkeypatch):
    if sys.platform != 'win32':
        pytest.skip('Windows shortcut test')
    desktop = tmp_path / 'desktop'
    monkeypatch.setenv('AGENT_BENCH_DESKTOP_DIR', str(desktop))
    monkeypatch.delenv('AGENT_BENCH_INSTALLER', raising=False)
    state = _make_state()
    state.install_root = ROOT
    try:
        with TestClient(create_app(state)) as client:
            before = client.get('/api/installer').json()
            assert before['desktopShortcut']['exists'] is False

            response = client.post('/api/installer/shortcut')
            assert response.status_code == 200, response.text
            result = response.json()
            assert result['ok'] is True
            shortcut = Path(result['path'])
            assert shortcut.is_file()
            assert shortcut == desktop / 'Agent Bench.lnk'

            readback = installer_support.read_shortcut(shortcut)
            assert Path(readback['target']).is_file()
            assert 'run_demo.py' in readback['arguments']
            assert '--installed' in readback['arguments']
            assert '--demo' not in readback['arguments']
            assert Path(readback['workingDirectory']).resolve() == ROOT.resolve()
            assert 'Agent Bench' in readback['description']

            after = client.get('/api/installer').json()
            assert after['desktopShortcut']['exists'] is True
            assert after['desktopShortcut']['path'] == str(desktop / 'Agent Bench.lnk')

            # Existing files are always preserved; create a fresh safe name.
            before_again = _snapshot_regular_files(desktop)
            again = client.post('/api/installer/shortcut')
            assert again.status_code == 200
            again_data = again.json()
            assert again_data['ok'] is True
            assert Path(again_data['path']) == desktop / 'Agent Bench (2).lnk'
            assert again_data['name'] == 'Agent Bench (2).lnk'
            assert shortcut.is_file()
            assert set(_snapshot_regular_files(desktop).items()) >= set(before_again.items())
            after_again = client.get('/api/installer').json()
            assert after_again['desktopShortcut']['exists'] is True
            assert after_again['desktopShortcut']['path'] == str(desktop / 'Agent Bench (2).lnk')
    finally:
        state.stop()


def test_desktop_shortcut_helper_rejects_unsafe_targets_and_preserves_unknown_files(tmp_path):
    if sys.platform != 'win32':
        pytest.skip('Windows shortcut test')
    app_root = tmp_path / 'app'
    app_root.mkdir()
    (app_root / 'run_demo.py').write_text('print("keep")\n', encoding='utf-8')
    app_before = _snapshot_regular_files(app_root)

    real_desktop = tmp_path / 'real-desktop'
    real_desktop.mkdir()
    (real_desktop / 'keep.txt').write_text('desktop data', encoding='utf-8')
    real_before = _snapshot_regular_files(real_desktop)
    link_parent = tmp_path / 'desktop-link-parent'
    _make_junction(link_parent, real_desktop)
    try:
        with pytest.raises(OSError):
            installer_support.create_desktop_shortcut(
                root=app_root, desktop_override=link_parent / 'Desktop')
        assert _snapshot_regular_files(real_desktop) == real_before
        assert not (real_desktop / 'Desktop').exists()
    finally:
        _remove_junction(link_parent)

    desktop_link = tmp_path / 'desktop-itself-link'
    _make_junction(desktop_link, real_desktop)
    try:
        with pytest.raises(OSError):
            installer_support.create_desktop_shortcut(
                root=app_root, desktop_override=desktop_link)
        assert _snapshot_regular_files(real_desktop) == real_before
    finally:
        _remove_junction(desktop_link)

    with pytest.raises(OSError):
        installer_support.create_desktop_shortcut(root=app_root, desktop_override=app_root)
    assert _snapshot_regular_files(app_root) == app_before

    overlap_parent = tmp_path / 'overlap-parent'
    overlap_parent.mkdir()
    overlap_app = overlap_parent / 'installed'
    overlap_app.mkdir()
    (overlap_app / 'run_demo.py').write_text('print("keep")\n', encoding='utf-8')
    overlap_before = _snapshot_regular_files(overlap_parent)
    with pytest.raises(OSError):
        installer_support.create_desktop_shortcut(root=overlap_app, desktop_override=overlap_parent)
    assert _snapshot_regular_files(overlap_parent) == overlap_before
    assert not (overlap_parent / 'Agent Bench.lnk').exists()

    unknown_desktop = tmp_path / 'unknown-desktop'
    unknown_desktop.mkdir()
    unknown = unknown_desktop / 'Agent Bench.lnk'
    unknown_bytes = b'unknown user file, not a shortcut'
    unknown.write_bytes(unknown_bytes)
    result = installer_support.create_desktop_shortcut(
        root=app_root, desktop_override=unknown_desktop)
    assert result['ok'] is True
    chosen = Path(result['path'])
    assert chosen == unknown_desktop / 'Agent Bench (2).lnk'
    assert chosen.is_file()
    assert unknown.read_bytes() == unknown_bytes
    readback = installer_support.read_shortcut(chosen)
    assert Path(readback['target']).is_file()
    assert Path(readback['workingDirectory']).resolve() == app_root.resolve()
    assert 'run_demo.py' in readback['arguments'] and '--installed' in readback['arguments']
    assert '--demo' not in readback['arguments']
    status = installer_support.shortcut_status(app_root, unknown_desktop)
    assert status['path'] == str(unknown_desktop / 'Agent Bench (2).lnk')
    assert status['exists'] is True
    again_result = installer_support.create_desktop_shortcut(
        root=app_root, desktop_override=unknown_desktop)
    assert Path(again_result['path']) == unknown_desktop / 'Agent Bench (3).lnk'
    assert unknown.read_bytes() == unknown_bytes
    assert sorted(path.name for path in unknown_desktop.glob('*.lnk')) == [
        'Agent Bench (2).lnk', 'Agent Bench (3).lnk', 'Agent Bench.lnk']
    status_again = installer_support.shortcut_status(app_root, unknown_desktop)
    assert status_again['path'] == str(unknown_desktop / 'Agent Bench (3).lnk')
    assert status_again['exists'] is True

    dir_desktop = tmp_path / 'dir-desktop'
    (dir_desktop / 'Agent Bench.lnk').mkdir(parents=True)
    (dir_desktop / 'Agent Bench.lnk' / 'keep.txt').write_text('keep dir', encoding='utf-8')
    dir_before = _snapshot_regular_files(dir_desktop)
    with pytest.raises(OSError):
        installer_support.create_desktop_shortcut(root=app_root, desktop_override=dir_desktop)
    assert _snapshot_regular_files(dir_desktop) == dir_before
    assert not list(dir_desktop.glob('.AgentBench-*.lnk'))

    junction_desktop = tmp_path / 'junction-desktop'
    junction_desktop.mkdir()
    target_dir = tmp_path / 'shortcut-name-target'
    target_dir.mkdir()
    (target_dir / 'keep.txt').write_text('keep target', encoding='utf-8')
    target_before = _snapshot_regular_files(target_dir)
    name_junction = junction_desktop / 'Agent Bench.lnk'
    _make_junction(name_junction, target_dir)
    try:
        with pytest.raises(OSError):
            installer_support.create_desktop_shortcut(root=app_root, desktop_override=junction_desktop)
        assert _snapshot_regular_files(target_dir) == target_before
    finally:
        _remove_junction(name_junction)
    assert _snapshot_regular_files(app_root) == app_before


def test_desktop_shortcut_helper_preserves_forged_friendly_shortcut(tmp_path):
    if sys.platform != 'win32':
        pytest.skip('Windows shortcut test')
    app_root = tmp_path / 'app'
    app_root.mkdir()
    (app_root / 'run_demo.py').write_text('print("keep")\n', encoding='utf-8')
    other_root = tmp_path / 'other-app'
    other_root.mkdir()
    desktop = tmp_path / 'desktop-forged'
    desktop.mkdir()
    forged_path = desktop / 'Agent Bench.lnk'
    forged_spec = {
        'target': str(installer_support._python_launcher()),
        'arguments': '-c "run_demo.py --demo"',
        'workingDirectory': str(other_root),
        'description': 'Agent Bench · forged shortcut from another directory',
        'icon': str(installer_support._python_launcher()),
    }
    installer_support._create_shortcut_powershell(forged_path, forged_spec)
    assert forged_path.is_file()
    forged_bytes = forged_path.read_bytes()
    result = installer_support.create_desktop_shortcut(root=app_root, desktop_override=desktop)
    assert Path(result['path']) == desktop / 'Agent Bench (2).lnk'
    assert result['name'] == 'Agent Bench (2).lnk'
    assert forged_path.read_bytes() == forged_bytes
    status = installer_support.shortcut_status(app_root, desktop)
    assert status['path'] == str(desktop / 'Agent Bench (2).lnk')
    assert status['exists'] is True
    readback = installer_support.read_shortcut(desktop / 'Agent Bench (2).lnk')
    assert Path(readback['workingDirectory']).resolve() == app_root.resolve()
    assert readback['arguments'] == result['arguments']


def test_desktop_shortcut_helper_never_overwrites_concurrent_file(tmp_path, monkeypatch):
    if sys.platform != 'win32':
        pytest.skip('Windows shortcut test')
    app_root = tmp_path / 'app'
    app_root.mkdir()
    (app_root / 'run_demo.py').write_text('print("keep")\n', encoding='utf-8')
    desktop = tmp_path / 'desktop-race'
    desktop.mkdir()
    real_rename = os.rename
    raced = {'done': False}

    def racing_rename(src, dst):
        if not raced['done'] and Path(dst).parent == desktop:
            raced['done'] = True
            Path(dst).write_bytes(b'concurrent user placeholder')
        return real_rename(src, dst)

    monkeypatch.setattr(installer_support.os, 'rename', racing_rename)
    result = installer_support.create_desktop_shortcut(root=app_root, desktop_override=desktop)
    assert raced['done'] is True
    placeholder = desktop / 'Agent Bench.lnk'
    assert placeholder.read_bytes() == b'concurrent user placeholder'
    assert Path(result['path']) == desktop / 'Agent Bench (2).lnk'
    assert result['name'] == 'Agent Bench (2).lnk'
    assert not list(desktop.glob('.AgentBench-*.lnk'))
    status = installer_support.shortcut_status(app_root, desktop)
    assert status['path'] == str(desktop / 'Agent Bench (2).lnk')
    assert status['exists'] is True
    readback = installer_support.read_shortcut(desktop / 'Agent Bench (2).lnk')
    assert Path(readback['workingDirectory']).resolve() == app_root.resolve()


def test_desktop_shortcut_helper_protects_isolated_original_install_dir(tmp_path):
    if sys.platform != 'win32':
        pytest.skip('Windows shortcut test')
    original = tmp_path / 'original-app'
    original.mkdir()
    (original / 'run_demo.py').write_text('print("original")\n', encoding='utf-8')
    (original / 'user-data.txt').write_text('preserve original install', encoding='utf-8')
    original_before = _snapshot_regular_files(original)
    isolated = tmp_path / 'original-app-isolated-20261218'
    isolated.mkdir()
    (isolated / 'run_demo.py').write_text('print("isolated")\n', encoding='utf-8')
    (isolated / 'install-info.json').write_text(json.dumps({
        'app': 'Agent Bench',
        'installDir': str(isolated),
        'requestedInstallDir': str(original),
        'isolated': True,
    }), encoding='utf-8')
    for desktop_override in (original, original / 'Desktop', tmp_path):
        with pytest.raises(OSError):
            installer_support.create_desktop_shortcut(
                root=isolated, desktop_override=desktop_override)
    assert _snapshot_regular_files(original) == original_before
    assert not list(original.glob('*.lnk'))
    assert not (original / 'Desktop').exists()
    assert not (tmp_path / 'Agent Bench.lnk').exists()


def test_desktop_shortcut_helper_prefers_installed_venv_and_reports_fallback_status(tmp_path):
    if sys.platform != 'win32':
        pytest.skip('Windows shortcut test')
    app_root = tmp_path / 'installed-root'
    scripts = app_root / '.venv' / 'Scripts'
    scripts.mkdir(parents=True)
    (scripts / 'pythonw.exe').write_bytes(b'installed venv launcher placeholder')
    (app_root / 'AgentBench.ico').write_bytes(b'icon placeholder')
    (app_root / 'run_demo.py').write_text('print("installed")\n', encoding='utf-8')
    desktop = tmp_path / 'desktop-installed-venv'
    desktop.mkdir()

    spec = installer_support.launcher_command(app_root)
    assert Path(spec['target']) == scripts / 'pythonw.exe'
    assert Path(spec['icon']) == app_root / 'AgentBench.ico'
    assert '--installed' in spec['arguments'] and '--demo' not in spec['arguments']
    canonical = desktop / 'Agent Bench.lnk'
    installer_support._create_shortcut_powershell(canonical, spec)
    status = installer_support.shortcut_status(app_root, desktop)
    assert status['path'] == str(canonical)
    assert status['name'] == 'Agent Bench.lnk'
    assert status['exists'] is True

    # Even an exact matching existing shortcut is preserved; a new safe name is used.
    before = canonical.read_bytes()
    result = installer_support.create_desktop_shortcut(root=app_root, desktop_override=desktop)
    assert canonical.read_bytes() == before
    assert Path(result['path']) == desktop / 'Agent Bench (2).lnk'
    status_after = installer_support.shortcut_status(app_root, desktop)
    assert status_after['path'] == str(desktop / 'Agent Bench (2).lnk')
    assert status_after['name'] == 'Agent Bench (2).lnk'
    assert status_after['exists'] is True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def _new_owned_processes(run_demo: Path, before_pids: set[int],
                         launched_after: float) -> dict[int, object]:
    import psutil
    run_key = os.path.normcase(str(run_demo.resolve()))
    owned: dict[int, object] = {}
    for proc in psutil.process_iter(['pid', 'cmdline', 'create_time']):
        try:
            pid = proc.info['pid']
            if pid in before_pids:
                continue
            created = proc.info.get('create_time') or 0
            if created and created < launched_after - 1.0:
                continue
            cmdline = ' '.join(proc.info.get('cmdline') or [])
        except Exception:
            continue
        if run_key not in os.path.normcase(cmdline):
            continue
        owned[pid] = proc
        try:
            for child in proc.children(recursive=True):
                if child.pid not in before_pids:
                    owned[child.pid] = child
        except Exception:
            pass
    return owned


def _terminate_owned_processes(owned: dict[int, object]) -> None:
    import psutil
    if not owned:
        return
    procs = list(owned.values())
    for proc in procs:
        try:
            proc.terminate()
        except Exception:
            pass
    _, alive = psutil.wait_procs(procs, timeout=5)
    for proc in alive:
        try:
            proc.kill()
        except Exception:
            pass
    if alive:
        psutil.wait_procs(alive, timeout=3)


def _verify_shortcut_launches_ui(shortcut: Path, install_dir: Path, monkeypatch) -> None:
    """Launch the real .lnk through the Windows shell and verify the served UI."""
    import psutil
    port = _free_port()
    monkeypatch.setenv('AGENT_BENCH_PORT', str(port))
    monkeypatch.setenv('AGENT_BENCH_NO_BROWSER', '1')
    run_demo = install_dir / 'run_demo.py'
    host_dir = install_dir / 'host'
    assert run_demo.is_file()
    before_pids = {proc.pid for proc in psutil.process_iter(['pid'])}
    launched_after = time.time()
    owned: dict[int, object] = {}
    os.startfile(str(shortcut))  # type: ignore[attr-defined]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f'http://127.0.0.1:{port}'
    deadline = time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            owned.update(_new_owned_processes(run_demo, before_pids, launched_after))
            try:
                with opener.open(base + '/api/ready', timeout=1) as response:
                    if response.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        else:
            raise AssertionError('desktop shortcut did not start the local Agent Bench server')
        with opener.open(base + '/', timeout=5) as response:
            assert response.status == 200
            html = response.read().decode('utf-8')
        assert 'Agent Bench' in html
        assert 'id="btn-installer"' in html
        assert 'id="btn-desktop-shortcut"' in html
        with opener.open(base + '/static/app.js', timeout=5) as response:
            assert response.status == 200
            assert '/api/installer' in response.read().decode('utf-8')
        host_exe = (host_dir / 'BenchWebViewHost.exe').resolve()
        if host_exe.is_file():
            host_key = os.path.normcase(str(host_exe))
            host_deadline = time.monotonic() + 15
            while time.monotonic() < host_deadline:
                owned.update(_new_owned_processes(run_demo, before_pids, launched_after))
                found = False
                for proc in owned.values():
                    try:
                        exe = proc.exe()
                    except Exception:
                        continue
                    if exe and os.path.normcase(str(Path(exe).resolve())) == host_key:
                        found = True
                        break
                if found:
                    break
                time.sleep(0.1)
            else:
                raise AssertionError('desktop shortcut did not launch the native WebView2 host')
    finally:
        owned.update(_new_owned_processes(run_demo, before_pids, launched_after))
        _terminate_owned_processes(owned)


def test_frontend_installer_entry_contract():
    state = _make_state()
    try:
        with TestClient(create_app(state)) as client:
            html = client.get('/').text
            assert 'id="btn-installer"' in html
            assert 'id="btn-update-download"' in html
            assert 'id="installer-fallback-link"' in html
            assert 'id="btn-desktop-shortcut"' in html
            assert '检查更新' in html
            assert '创建桌面快捷方式' in html
            assert 'class="sidebar-update-row"' in html
            assert 'class="sidebar-btn sidebar-update-download hidden"' in html
            assert 'class="sidebar-btn subtle installer-fallback-link hidden"' in html

            app_js = client.get('/static/app.js').text
            assert '/api/update/check' in app_js
            assert '/api/installer/shortcut' in app_js
            assert '/api/action/open-installer-release' in app_js
            assert 'btn-update-download' in app_js
            assert 'installer-fallback-link' in app_js
            assert 'if (!res.ok || !data || !data.ok)' in app_js
            assert 'data.downloadUrl' in app_js
            assert "fallback.classList.remove('hidden')" in app_js
            assert '浏览器未能自动打开' in app_js

            css = client.get('/static/styles.css').text
            assert '.sidebar-footer-actions' in css
            assert '.sidebar-update-row' in css
            assert '.sidebar-update-download' in css
            assert '.installer-fallback-link' in css
    finally:
        state.stop()


def test_update_check_version_compare_and_direct_exe_asset(monkeypatch, tmp_path):
    installer_support.clear_update_cache()
    assert installer_support.is_newer_version('1.1.4', '1.1.3') is True
    assert installer_support.is_newer_version('v1.2.0', '1.1.3') is True
    assert installer_support.is_newer_version('1.2', '1.1.3') is True
    assert installer_support.is_newer_version('1.1.3', '1.1.3') is False
    assert installer_support.is_newer_version('1.1.2', '1.1.3') is False
    assert installer_support.is_newer_version('1.1.4', '1.1.4-rc1') is True
    assert installer_support.is_newer_version('1.1.4-rc1', '1.1.4') is False

    exe_url = f'https://github.com/{RELEASE_REPO}/releases/download/v9.9.9/AgentBench-Setup-9.9.9-win-x64.exe'
    rel_url = f'https://github.com/{RELEASE_REPO}/releases/tag/v9.9.9'
    calls = {'count': 0}

    def fake_fetch(timeout=8.0, current_version=APP_VERSION):
        calls['count'] += 1
        return {
            'tag_name': 'v9.9.9',
            'html_url': rel_url,
            'assets': [
                {'name': 'AgentBench-9.9.9-win-x64.zip', 'browser_download_url': f'https://github.com/{RELEASE_REPO}/releases/download/v9.9.9/AgentBench-9.9.9-win-x64.zip'},
                {'name': 'AgentBench-Setup-9.9.9-win-x64.exe', 'browser_download_url': exe_url},
            ],
        }

    monkeypatch.setattr(installer_support, '_fetch_latest_release', fake_fetch)

    # Capture / Demo offline state MUST block /api/update/check with 0 outbound calls
    offline_state = _make_state()
    try:
        with TestClient(create_app(offline_state)) as offline_client:
            blocked = offline_client.get('/api/update/check').json()
            assert blocked['ok'] is False
            assert blocked['offline'] is True
            assert blocked['hasUpdate'] is False
            assert calls['count'] == 0
    finally:
        offline_state.stop()

    # Live / Installed interactive state allows update checks via the mocked fetch stub
    import live_agents as LA
    import agent_registry as AR
    class _StubLive:
        def __init__(self, *, adapters, on_refresh):
            self._snapshot = {'generated_at': time.time(), 'sources': [], 'agents': [], 'events': [], 'totals': {}}
        def set_ctx_store(self, _store): pass
        def sync_adapters(self, _adapters): pass
        def start(self): pass
        def stop(self): pass
        def refresh_once(self): pass
        def snapshot(self): return self._snapshot
    monkeypatch.setattr(AR, 'refresh_registry', lambda scan_host=True, **kw: {})
    monkeypatch.setattr(LA, 'LiveAgentService', _StubLive)

    state = BenchBackendState(
        use_live_host=True,
        installed=True,
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=False,
        is_smoke=False,
        live_home=tmp_path / 'live-home',
    )
    try:
        with TestClient(create_app(state)) as client:
            first = client.get('/api/update/check').json()
            assert first['ok'] is True
            assert first['hasUpdate'] is True
            assert first['latestVersion'] == '9.9.9'
            assert first['assetName'] == 'AgentBench-Setup-9.9.9-win-x64.exe'
            assert first['downloadUrl'] == exe_url
            assert first['directInstaller'] is True
            assert first['cached'] is False
            assert calls['count'] == 1

            second = client.get('/api/update/check').json()
            assert second['cached'] is True
            assert calls['count'] == 1

            forced = client.get('/api/update/check?force=1').json()
            assert forced['cached'] is False
            assert calls['count'] == 2

            opened = []
            monkeypatch.setattr(installer_support.webbrowser, 'open', lambda url: (opened.append(url), True)[1])
            resp = client.post('/api/action/open-installer-release', json={'url': exe_url})
            assert resp.status_code == 200
            assert resp.json()['ok'] is True
            assert opened == [exe_url]

            rejected = client.post('/api/action/open-installer-release', json={'url': 'https://evil.example/a.exe'})
            assert rejected.status_code == 400
            assert rejected.json()['ok'] is False
    finally:
        installer_support.clear_update_cache()
        state.stop()


def test_update_check_up_to_date_and_error_fallback(monkeypatch):
    installer_support.clear_update_cache()
    monkeypatch.setattr(
        installer_support,
        '_fetch_latest_release',
        lambda timeout=8.0, current_version=APP_VERSION: {
            'tag_name': f'v{APP_VERSION}',
            'html_url': f'https://github.com/{RELEASE_REPO}/releases/tag/v{APP_VERSION}',
            'assets': [],
        },
    )
    same = installer_support.check_for_updates(force=True)
    assert same['ok'] is True
    assert same['hasUpdate'] is False
    assert same['latestVersion'] == APP_VERSION

    def boom(timeout=8.0, current_version=APP_VERSION):
        raise OSError('network unreachable')

    monkeypatch.setattr(installer_support, '_fetch_latest_release', boom)
    failed = installer_support.check_for_updates(force=True)
    assert failed['ok'] is False
    assert failed['hasUpdate'] is False
    assert '检查更新失败' in str(failed['error'])
    installer_support.clear_update_cache()



def test_build_installer_payload_allowlist_excludes_local_demo_and_user_data(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        'build_installer_payload_module', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    fake_root = tmp_path / 'repo'
    safe_files = {
        'run_demo.py': b'# launcher\n',
        'backend_server.py': b'# backend\n',
        'version.py': b'APP_VERSION = "1.1.1"\n',
        'requirements.txt': b'fastapi\n',
        'README.md': b'# readme\n',
        'README.en.md': b'# readme en\n',
        'SNOWY_DEMO.md': b'# snowy demo\n',
        'LICENSE': b'MIT\n',
        'SECURITY.md': b'# security\n',
        'CONTRIBUTING.md': b'# contributing\n',
        'design-tokens.json': b'{"tokens": {}}\n',
        'app/bench_core.py': b'# core\n',
        'app/bench_fingerprint_mcp.py': b'# mcp\n',
        'app/local_proxy.py': b'# proxy\n',
        'app/offline_fixtures.py': b'# fixtures\n',
        'app/cli_metadata.cjs': b'module.exports = {};\n',
        'app/data/shared_detector.bin': b'detector',
        'app/data/dubias_demo_samples.json': b'{"reference": true}\n',
        'app/data/THIRD_PARTY_NOTICES.md': b'# notices\n',
        'app/data/DUBIAS-LICENSE.txt': b'license\n',
        'app/data/PAMELA-LICENSE.txt': b'license\n',
        'web/index.html': b'<!doctype html>\n',
        'web/app.js': b'// ui\n',
        'host/build.ps1': b'# host build\n',
        'host/BenchWebViewHost.cs': b'// host\n',
    }
    local_only = {
        'local_demo_data.py': b'LOCAL_DEMO_SENTINEL_ROOT',
        'appearance.json': b'{"local": true}',
        'banks.json': b'{"private": true}',
        'evidence/monitor.png': b'LOCAL_DEMO_SENTINEL_EVIDENCE',
        'mcp-data/custom-fingerprint-bank.json': b'LOCAL_DEMO_SENTINEL_MCP',
        'mcp-data/ident-runs.json': b'LOCAL_DEMO_SENTINEL_MCP_RUNS',
        'dist/AgentBench-Setup-1.1.1-win-x64.exe': b'LOCAL_DEMO_SENTINEL_BUILD',
        'app/local_demo.py': b'LOCAL_DEMO_SENTINEL_APP_SCRIPT',
        'app/local-state.json': b'LOCAL_DEMO_SENTINEL_APP_STATE',
        'app/data/custom-fingerprint-bank.json': b'LOCAL_DEMO_SENTINEL_BANK',
        'app/data/ident-runs.json': b'LOCAL_DEMO_SENTINEL_IDENT_RUNS',
        'app/data/fingerprint-state.json': b'LOCAL_DEMO_SENTINEL_STATE',
        'app/data/bench.sqlite3': b'LOCAL_DEMO_SENTINEL_SQLITE',
        'app/data/bench.sqlite3-wal': b'LOCAL_DEMO_SENTINEL_WAL',
        'app/data/monitor-events.jsonl': b'LOCAL_DEMO_SENTINEL_EVENTS',
        'app/data/local-demo-samples.json': b'LOCAL_DEMO_SENTINEL_SAMPLES',
        'app/data/runs/demo-monitor-run-0001/result.json': b'LOCAL_DEMO_SENTINEL_RUN',
        'app/data/agent-logos/codex.png': b'LOCAL_DEMO_SENTINEL_LOGO',
        'app/data/model-catalog.json': b'LOCAL_DEMO_SENTINEL_CATALOG',
        'web/local-demo.json': b'LOCAL_DEMO_SENTINEL_WEB',
        'web/debug.log': b'LOCAL_DEMO_SENTINEL_LOG',
        'web/local.js': b'LOCAL_DEMO_SENTINEL_WEB_SCRIPT',
    }
    for relative, content in {**safe_files, **local_only}.items():
        path = fake_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    (fake_root / 'release-files.txt').write_text(
        ''.join(f'runtime {name}\n' for name in safe_files), encoding='utf-8')
    monkeypatch.setattr(module, 'ROOT', fake_root)
    payload = module.collect_payload_files(include_host=False)
    names = {arcname for _, arcname in payload}
    assert set(safe_files) <= names
    assert names.isdisjoint(local_only)
    assert all(str(path).startswith(str(fake_root)) for path, _ in payload)

    icon = tmp_path / 'AgentBench.ico'
    icon.write_bytes(b'icon')
    staging = tmp_path / 'staging'
    module.stage_payload(staging, '1.1.1', icon)
    portable = tmp_path / 'portable.zip'
    module.zip_staging(staging, portable)
    from zipfile import ZipFile
    with ZipFile(portable) as archive:
        archived = set(archive.namelist())
    assert set(safe_files) <= archived
    assert archived.isdisjoint(local_only)

    # Filtering must never clean or move data from the developer checkout.
    for relative, content in local_only.items():
        assert (fake_root / relative).read_bytes() == content


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_fresh_install_strips_local_demo_data_and_preserves_existing_user_data(tmp_path):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    source = tmp_path / 'source'
    shutil.copytree(
        ROOT, source,
        ignore=shutil.ignore_patterns(
            '.git', '.venv', 'build', 'dist', '__pycache__', '.pytest_cache',
            'node_modules', 'evidence', 'mcp-data'),
    )
    local_only = {
        'appearance.json': 'LOCAL_DEMO_SENTINEL_APPEARANCE',
        'local_demo_data.py': 'LOCAL_DEMO_SENTINEL_ROOT_SCRIPT',
        'app/local_demo.py': 'LOCAL_DEMO_SENTINEL_APP_SCRIPT',
        'app/data/custom-fingerprint-bank.json': 'LOCAL_DEMO_SENTINEL_BANK',
        'app/data/ident-runs.json': 'LOCAL_DEMO_SENTINEL_IDENT_RUNS',
        'app/data/fingerprint-state.json': 'LOCAL_DEMO_SENTINEL_STATE',
        'app/data/bench.sqlite3': 'LOCAL_DEMO_SENTINEL_SQLITE',
        'app/data/local-demo-samples.json': 'LOCAL_DEMO_SENTINEL_SAMPLES',
        'app/data/runs/demo-monitor-run-0001/result.json': 'LOCAL_DEMO_SENTINEL_RUN',
        'app/data/agent-logos/codex.png': 'LOCAL_DEMO_SENTINEL_LOGO',
        'web/local-demo.json': 'LOCAL_DEMO_SENTINEL_WEB',
        'web/debug.log': 'LOCAL_DEMO_SENTINEL_LOG',
    }
    for relative, content in local_only.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
    local_before = {
        relative: (source / relative).read_bytes() for relative in local_only
    }

    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(source / 'tools' / 'build_installer.py'),
         '--skip-host', '--output-dir', str(dist)],
        cwd=str(source), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / f'AgentBench-Setup-{APP_VERSION}-win-x64.exe'
    portable = dist / f'AgentBench-{APP_VERSION}-win-x64.zip'

    from zipfile import ZipFile
    with ZipFile(portable) as archive:
        names = set(archive.namelist())
    assert 'app/data/shared_detector.bin' in names
    assert 'app/data/dubias_demo_samples.json' in names
    assert names.isdisjoint(local_only)
    assert {'app/app.py', 'app/ui_snowy.py', 'web/agent-icons.js', 'web/snow.js',
            'web/fonts/Inter-Variable.woff2', 'app/assets/weather/snowy.svg',
            'app/agent_registry.py', 'app/tests/ui_smoke.py', 'start-live.cmd'} <= names
    for relative, content in local_before.items():
        assert (source / relative).read_bytes() == content

    fresh = tmp_path / 'fresh-install'
    desktop = tmp_path / 'desktop'
    installer = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(fresh),
         '--shortcut-dir', str(desktop), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180,
    )
    error_log = fresh / 'install-error.log'
    assert installer.returncode == 0, (
        f'installer failed rc={installer.returncode}\n' +
        (error_log.read_text('utf-8') if error_log.is_file() else '') + '\n' +
        installer.stdout + installer.stderr)
    for relative in local_only:
        assert not (fresh / relative).exists(), relative
    for relative in ('app/data/shared_detector.bin', 'web/index.html', 'app/bench_core.py'):
        assert (fresh / relative).is_file(), relative

    # Reinstalling over an existing install must leave every existing user
    # data file byte-for-byte intact and isolate the new clean copy.
    existing = tmp_path / 'existing-install'
    (existing / 'app' / 'data').mkdir(parents=True)
    user_data = {
        'appearance.json': b'{"userTheme": "custom"}',
        'app/data/custom-fingerprint-bank.json': b'{"enrolled": ["my-model"]}',
        'app/data/ident-runs.json': b'[{"run": "keep-me"}]',
        'notes/private.txt': b'LOCAL_DEMO_SENTINEL_EXISTING_USER',
    }
    for relative, content in user_data.items():
        path = existing / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    existing_before = _snapshot_regular_files(existing)
    reinstall = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(existing),
         '--shortcut-dir', str(tmp_path / 'desktop-reinstall'), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180,
    )
    assert reinstall.returncode == 0, reinstall.stdout + reinstall.stderr
    assert _snapshot_regular_files(existing) == existing_before
    isolated = sorted(tmp_path.glob('existing-install-isolated-*'))
    assert len(isolated) == 1
    for relative in local_only:
        assert not (isolated[0] / relative).exists(), relative
    assert (isolated[0] / 'app/data/shared_detector.bin').is_file()


def test_wheelhouse_validation_enforces_python_314_x64(tmp_path):
    spec = importlib.util.spec_from_file_location(
        'build_installer_module', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    valid = _fake_wheelhouse(tmp_path / 'valid')
    assert module.wheelhouse_problems(valid) == []

    abi3 = _fake_wheelhouse(tmp_path / 'abi3')
    (abi3 / 'psutil-7.2.2-py3-none-any.whl').unlink()
    _write_fake_wheel(abi3, 'psutil', '7.2.2', 'psutil.py', tag='cp37-abi3-win_amd64')
    assert module.wheelhouse_problems(abi3) == []
    (abi3 / 'psutil-7.2.2-cp37-abi3-win_amd64.whl').unlink()
    _write_fake_wheel(abi3, 'psutil', '7.2.2', 'psutil.py', tag='cp313-abi3-win_amd64')
    assert module.wheelhouse_problems(abi3) == []

    missing = _fake_wheelhouse(tmp_path / 'missing')
    (missing / 'uvicorn-0.58.0-py3-none-any.whl').unlink()
    missing_problems = module.wheelhouse_problems(missing)
    assert missing_problems
    assert 'uvicorn' in ' '.join(missing_problems).lower()

    wrong_python = _fake_wheelhouse(tmp_path / 'wrong-python')
    (wrong_python / 'Pillow-13.0.0-cp314-cp314-win_amd64.whl').unlink()
    _write_fake_wheel(wrong_python, 'Pillow', '13.0.0', 'PIL.py',
                      tag='cp313-cp313-win_amd64')
    wrong_python_problems = ' '.join(module.wheelhouse_problems(wrong_python))
    assert 'cp313-cp313-win_amd64' in wrong_python_problems
    assert 'no tag compatible' in wrong_python_problems

    wrong_arch = tmp_path / 'wrong-arch'
    _write_fake_wheel(wrong_arch, 'Pillow', '13.0.0', 'PIL.py',
                      tag='cp314-cp314-win_arm64')
    wrong_arch_problems = ' '.join(module.wheelhouse_problems(wrong_arch))
    assert 'win_arm64' in wrong_arch_problems
    assert 'no tag compatible' in wrong_arch_problems


@pytest.mark.parametrize('damage', ['missing', 'corrupt'])
def test_ensure_wheelhouse_validation_failure_preserves_cache_and_does_not_download(
        tmp_path, monkeypatch, damage):
    spec = importlib.util.spec_from_file_location(
        'build_installer_module', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    fake_root = tmp_path / 'project'
    (fake_root / 'build').mkdir(parents=True)
    shutil.copy2(ROOT / 'requirements.txt', fake_root / 'requirements.txt')
    shutil.copy2(ROOT / 'constraints.txt', fake_root / 'constraints.txt')
    wheelhouse = _fake_wheelhouse(fake_root / 'build')
    if damage == 'missing':
        (wheelhouse / 'uvicorn-0.58.0-py3-none-any.whl').unlink()
    else:
        (wheelhouse / 'fastapi-0.168.3-py3-none-any.whl').write_bytes(b'corrupt wheel bytes')
    monkeypatch.setattr(module, 'ROOT', fake_root)
    before = {path.name: path.read_bytes() for path in wheelhouse.iterdir() if path.is_file()}
    real_run = subprocess.run
    calls = []

    def spy(cmd, *args, **kwargs):
        calls.append(list(cmd))
        if 'download' in cmd:
            raise AssertionError(f'unexpected implicit wheel download: {cmd!r}')
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, 'run', spy)
    with pytest.raises(SystemExit) as exc:
        module.ensure_wheelhouse()
    assert 'untouched' in str(exc.value)
    assert '--dry-run' in ' '.join(' '.join(call) for call in calls)
    assert not any('download' in call for call in calls)
    after = {path.name: path.read_bytes() for path in wheelhouse.iterdir() if path.is_file()}
    assert after == before


def test_ensure_wheelhouse_refresh_preserves_old_cache_on_download_failure(
        tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        'build_installer_module', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    fake_root = tmp_path / 'project'
    (fake_root / 'build').mkdir(parents=True)
    shutil.copy2(ROOT / 'requirements.txt', fake_root / 'requirements.txt')
    shutil.copy2(ROOT / 'constraints.txt', fake_root / 'constraints.txt')
    target = _fake_wheelhouse(fake_root / 'build')
    sentinel = target / 'old-marker.txt'
    sentinel.write_text('old cache', encoding='utf-8')
    monkeypatch.setattr(module, 'ROOT', fake_root)
    before = {path.name: path.read_bytes() for path in target.iterdir() if path.is_file()}
    real_run = subprocess.run
    observed = []

    def fake_run(cmd, *args, **kwargs):
        if 'download' in cmd:
            observed.append((target.is_dir(), sentinel.read_text('utf-8')))
            destination = Path(cmd[cmd.index('-d') + 1])
            (destination / 'partial.whl').write_bytes(b'partial download')
            return subprocess.CompletedProcess(cmd, 1, '', 'simulated failure')
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, 'run', fake_run)
    with pytest.raises(SystemExit) as exc:
        module.ensure_wheelhouse(refresh=True)
    assert 'left untouched' in str(exc.value)
    assert observed == [(True, 'old cache')]
    after = {path.name: path.read_bytes() for path in target.iterdir() if path.is_file()}
    assert after == before
    assert not list(target.parent.glob('wheelhouse-download-*'))
    assert not list(target.parent.glob('wheelhouse-previous-*'))


def test_ensure_wheelhouse_refresh_preserves_old_cache_on_validation_failure(
        tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        'build_installer_module', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    fake_root = tmp_path / 'project'
    (fake_root / 'build').mkdir(parents=True)
    shutil.copy2(ROOT / 'requirements.txt', fake_root / 'requirements.txt')
    shutil.copy2(ROOT / 'constraints.txt', fake_root / 'constraints.txt')
    target = _fake_wheelhouse(fake_root / 'build')
    sentinel = target / 'old-marker.txt'
    sentinel.write_text('old cache', encoding='utf-8')
    source = _fake_wheelhouse(tmp_path / 'incomplete-source')
    (source / 'uvicorn-0.58.0-py3-none-any.whl').unlink()
    _write_fake_wheel(source, 'uvicorn', '0.58.0', 'uvicorn.py',
                      tag='cp313-cp313-win_amd64')
    monkeypatch.setattr(module, 'ROOT', fake_root)
    real_run = subprocess.run
    observed = []

    def fake_run(cmd, *args, **kwargs):
        if 'download' in cmd:
            destination = Path(cmd[cmd.index('-d') + 1])
            observed.append((target.is_dir(), sentinel.read_text('utf-8')))
            for wheel in source.iterdir():
                if wheel.is_file():
                    shutil.copy2(wheel, destination / wheel.name)
            return subprocess.CompletedProcess(cmd, 0, '', '')
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, 'run', fake_run)
    before = {path.name: path.read_bytes() for path in target.iterdir() if path.is_file()}
    with pytest.raises(SystemExit) as exc:
        module.ensure_wheelhouse(refresh=True)
    assert 'left untouched' in str(exc.value)
    assert 'no tag compatible' in str(exc.value)
    assert observed == [(True, 'old cache')]
    after = {path.name: path.read_bytes() for path in target.iterdir() if path.is_file()}
    assert after == before
    assert not list(target.parent.glob('wheelhouse-download-*'))
    assert not list(target.parent.glob('wheelhouse-previous-*'))


def test_ensure_wheelhouse_refresh_replaces_cache_only_after_validation(
        tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        'build_installer_module', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    fake_root = tmp_path / 'project'
    (fake_root / 'build').mkdir(parents=True)
    shutil.copy2(ROOT / 'requirements.txt', fake_root / 'requirements.txt')
    shutil.copy2(ROOT / 'constraints.txt', fake_root / 'constraints.txt')
    target = _fake_wheelhouse(fake_root / 'build')
    (target / 'old-marker.txt').write_text('old cache', encoding='utf-8')
    source = _fake_wheelhouse(tmp_path / 'source')
    monkeypatch.setattr(module, 'ROOT', fake_root)
    real_run = subprocess.run
    observed = []

    def fake_run(cmd, *args, **kwargs):
        if 'download' in cmd:
            destination = Path(cmd[cmd.index('-d') + 1])
            observed.append((target.is_dir(), (target / 'old-marker.txt').is_file(),
                             destination.is_dir()))
            for wheel in source.iterdir():
                if wheel.is_file():
                    shutil.copy2(wheel, destination / wheel.name)
            return subprocess.CompletedProcess(cmd, 0, '', '')
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, 'run', fake_run)
    refreshed = module.ensure_wheelhouse(refresh=True)
    assert refreshed == target
    assert observed == [(True, True, True)]
    assert not (target / 'old-marker.txt').exists()
    assert module.wheelhouse_problems(target) == []
    assert not list(target.parent.glob('wheelhouse-download-*'))
    assert not list(target.parent.glob('wheelhouse-previous-*'))


def test_wheelhouse_validation_reuses_existing_local_wheelhouse(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        'build_installer_module', ROOT / 'tools' / 'build_installer.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    fake_root = tmp_path / 'project'
    (fake_root / 'build').mkdir(parents=True)
    shutil.copy2(ROOT / 'requirements.txt', fake_root / 'requirements.txt')
    shutil.copy2(ROOT / 'constraints.txt', fake_root / 'constraints.txt')
    wheelhouse = _fake_wheelhouse(fake_root / 'build')
    monkeypatch.setattr(module, 'ROOT', fake_root)
    real_run = subprocess.run
    calls = []

    def spy(cmd, *args, **kwargs):
        calls.append(list(cmd))
        if 'download' in cmd:
            raise AssertionError(f'unexpected wheel download: {cmd!r}')
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, 'run', spy)
    reused = module.ensure_wheelhouse()
    assert reused == wheelhouse
    assert any('--dry-run' in call for call in calls)
    assert not any('download' in call for call in calls)


def _write_fake_wheel(wheelhouse: Path, name: str, version: str, module: str,
                      tag: str = 'py3-none-any') -> Path:
    from zipfile import ZIP_DEFLATED, ZipFile
    normalized = name.replace('-', '_').lower()
    dist_info = f'{normalized}-{version}.dist-info'
    filename = f'{normalized}-{version}-{tag}.whl'
    files = {
        module: f'__version__ = {version!r}\n',
        f'{dist_info}/METADATA': f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n\n',
        f'{dist_info}/WHEEL': (f'Wheel-Version: 1.0\nGenerator: fake\n'
                               f'Root-Is-Purelib: true\nTag: {tag}\n'),
    }
    files[f'{dist_info}/RECORD'] = ''.join(
        f'{path},,\n' for path in files) + f'{dist_info}/RECORD,,\n'
    wheelhouse.mkdir(parents=True, exist_ok=True)
    wheel = wheelhouse / filename
    with ZipFile(wheel, 'w', compression=ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return wheel


def _fake_wheelhouse(root: Path) -> Path:
    wheelhouse = root / 'wheelhouse'
    _write_fake_wheel(wheelhouse, 'certifi', '2026.11.20', 'certifi.py')
    _write_fake_wheel(wheelhouse, 'fastapi', '0.168.3', 'fastapi.py')
    _write_fake_wheel(wheelhouse, 'uvicorn', '0.58.0', 'uvicorn.py')
    _write_fake_wheel(wheelhouse, 'websockets', '17.4', 'websockets.py')
    _write_fake_wheel(wheelhouse, 'Pillow', '13.0.0', 'PIL.py',
                      tag='cp314-cp314-win_amd64')
    _write_fake_wheel(wheelhouse, 'psutil', '7.2.2', 'psutil.py')
    _write_fake_wheel(wheelhouse, 'numpy', '2.5.0', 'numpy/__init__.py', tag='cp314-cp314-win_amd64')
    _write_fake_wheel(wheelhouse, 'pywin32', '312', 'win32cred.py')
    _write_fake_wheel(wheelhouse, 'truststore', '0.10.5', 'truststore.py')
    return wheelhouse


def test_fake_wheelhouse_matches_requirements_txt(tmp_path: Path):
    """Contract test: keep _fake_wheelhouse in sync with requirements.txt pinned packages."""
    from tools.build_installer import wheelhouse_problems
    wheelhouse = _fake_wheelhouse(tmp_path)
    assert wheelhouse_problems(wheelhouse) == []


def _compile_fake_python(tmp_path: Path, trap: Path, version: str = '3.12',
                         bits: str = '64', prefix: str = '') -> Path:
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    assert csc.is_file(), 'No .NET Framework 4.8 C# compiler'
    tmp_path.mkdir(parents=True, exist_ok=True)

    def cs(value: str) -> str:
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'

    source = tmp_path / f'fake_python_{trap.stem}.cs'
    output = tmp_path / f'fake_python_{trap.stem}.exe'
    source.write_text(
        'using System;\n'
        'using System.IO;\n'
        'class FakePython {\n'
        '  static int Main(string[] args) {\n'
        f'    File.WriteAllText({cs(str(trap))}, "executed");\n'
        f'    Console.WriteLine({cs(version)});\n'
        f'    Console.WriteLine({cs(bits)});\n'
        f'    Console.WriteLine({cs(prefix)});\n'
        '    return 0;\n'
        '  }\n'
        '}\n', encoding='utf-8')
    built = subprocess.run(
        [str(csc), '/nologo', '/target:exe', f'/out:{output}', str(source)],
        capture_output=True, text=True, timeout=60)
    assert built.returncode == 0, built.stdout + '\n' + built.stderr
    return output


def _minimal_control_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ('SystemRoot', 'WINDIR', 'SystemDrive', 'ComSpec', 'TEMP', 'TMP',
                'PATH', 'PATHEXT'):
        value = os.environ.get(key)
        if value:
            env[key] = value
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONHOME', None)
    env.pop('PYTHONSTARTUP', None)
    return env


def _assert_fake_trap_control(fake_python: Path, trap: Path) -> None:
    if trap.exists():
        trap.unlink()
    control = subprocess.run(
        [str(fake_python)], cwd=str(fake_python.parent),
        env=_minimal_control_env(), capture_output=True, text=True, timeout=30)
    assert control.returncode == 0, control.stdout + '\n' + control.stderr
    assert trap.is_file(), 'fake Python trap must work with a cleared/minimal environment'
    assert trap.read_text('utf-8') == 'executed'
    trap.unlink()


def _read_optional_text(path: Path) -> str:
    return path.read_text('utf-8') if path.is_file() else ''


def _snapshot_regular_files(root: Path, skip_venv_link: bool = False,
                           skip_junction_names: frozenset[str] | set[str] = frozenset()) -> dict[str, str]:
    entries: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        if skip_venv_link and Path(dirpath) == root and '.venv' in dirnames:
            dirnames.remove('.venv')
        if skip_junction_names:
            dirnames[:] = [name for name in dirnames if name not in skip_junction_names]
        for filename in filenames:
            if filename in skip_junction_names:
                continue
            path = Path(dirpath) / filename
            entries[path.relative_to(root).as_posix()] = hashlib.sha256(
                path.read_bytes()).hexdigest()
    return entries


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_safe_reinstall_isolates_and_never_executes_replaced_interpreter(tmp_path):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    fake_wh = _fake_wheelhouse(tmp_path / 'fake-wheels')
    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(ROOT / 'tools' / 'build_installer.py'),
         '--skip-host', '--with-wheels', '--wheelhouse-dir', str(fake_wh),
         '--version', '0.0.0-reinstall', '--output-dir', str(dist)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / 'AgentBench-Setup-0.0.0-reinstall-win-x64.exe'
    install_dir = tmp_path / 'install-safe'
    desktop_dir = tmp_path / 'desktop-safe'
    env = os.environ.copy()
    env['PIP_NO_INDEX'] = '1'
    first = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(install_dir),
         '--shortcut-dir', str(desktop_dir), '--no-launch'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=300, env=env,
    )
    assert first.returncode == 0, first.stdout + '\n' + first.stderr
    first_info = json.loads((install_dir / 'install-info.json').read_text('utf-8'))
    assert first_info['isolated'] is False
    assert Path(first_info['installDir']).resolve() == install_dir.resolve()
    first_python = install_dir / '.venv' / 'Scripts' / 'python.exe'
    check_first = subprocess.run(
        [str(first_python), '-X', 'utf8', '-c',
         'import importlib.metadata as m; print(m.version("fastapi"), '
         'm.version("Pillow"), m.version("psutil"))'],
        cwd=str(install_dir), capture_output=True, text=True, timeout=60,
    )
    assert check_first.returncode == 0, check_first.stdout + '\n' + check_first.stderr
    assert check_first.stdout.strip() == '0.168.3 13.0.0 7.2.2'

    fake_trap = tmp_path / 'reinstall-fake-trap.txt'
    fake_python = _compile_fake_python(tmp_path / 'fake-python-build', trap=fake_trap)
    scripts = install_dir / '.venv' / 'Scripts'
    (scripts / 'python.exe').write_bytes(fake_python.read_bytes())
    (scripts / 'pythonw.exe').write_bytes(fake_python.read_bytes())
    (install_dir / 'run_demo.py').write_text('print("replaced user script")\n', encoding='utf-8')
    marker = install_dir / '.venv' / 'user-marker.txt'
    marker.write_text('existing env data', encoding='utf-8')
    before = _snapshot_regular_files(install_dir)

    again = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(install_dir),
         '--shortcut-dir', str(desktop_dir), '--no-launch'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=300, env=env,
    )
    error_log = install_dir / 'install-error.log'
    assert again.returncode == 0, (
        (error_log.read_text('utf-8') if error_log.is_file() else '') + '\n' +
        again.stdout + again.stderr)
    assert not fake_trap.exists(), 'reinstall executed a replaced interpreter in the old directory'
    assert _snapshot_regular_files(install_dir) == before
    assert not error_log.exists()

    isolated_dirs = sorted(tmp_path.glob('install-safe-isolated-*'))
    assert len(isolated_dirs) == 1
    new_dir = isolated_dirs[0]
    info = json.loads((new_dir / 'install-info.json').read_text('utf-8'))
    assert info['isolated'] is True
    assert Path(info['installDir']).resolve() == new_dir.resolve()
    assert Path(info['requestedInstallDir']).resolve() == install_dir.resolve()
    shortcut_path = Path(info['shortcut'])
    assert shortcut_path == desktop_dir / 'Agent Bench (2).lnk'
    readback = installer_support.read_shortcut(shortcut_path)
    assert Path(readback['target']).resolve() == (
        new_dir / '.venv' / 'Scripts' / 'pythonw.exe').resolve()
    assert Path(readback['workingDirectory']).resolve() == new_dir.resolve()
    old_shortcut = installer_support.read_shortcut(desktop_dir / 'Agent Bench.lnk')
    assert Path(old_shortcut['workingDirectory']).resolve() == install_dir.resolve()
    new_python = new_dir / '.venv' / 'Scripts' / 'python.exe'
    verify = subprocess.run(
        [str(new_python), '-X', 'utf8', '-c',
         'import sys, struct, importlib.metadata as m; '
         'import fastapi, uvicorn, websockets, PIL, psutil, win32cred; '
         'print(sys.version_info[:2]); print(struct.calcsize("P") * 8); '
         'print(m.version("fastapi"), m.version("Pillow"), m.version("psutil"))'],
        cwd=str(new_dir), capture_output=True, text=True, timeout=60,
    )
    assert verify.returncode == 0, verify.stdout + '\n' + verify.stderr
    lines = verify.stdout.splitlines()
    assert lines[0] == '(3, 14)'
    assert lines[1] == '64'
    assert lines[2] == '0.168.3 13.0.0 7.2.2'
    _assert_fake_trap_control(fake_python, fake_trap)


def _make_junction(link: Path, target: Path) -> None:
    made = subprocess.run(
        ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
        capture_output=True, text=True, timeout=30,
    )
    assert made.returncode == 0, made.stdout + made.stderr
    assert link.is_dir()


def _remove_junction(link: Path) -> None:
    if not link.exists():
        return
    try:
        os.rmdir(link)
    except OSError:
        subprocess.run(['cmd', '/c', 'rmdir', str(link)], capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_installer_isolates_nonempty_targets_and_preserves_generated_data(tmp_path):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    from zipfile import ZipFile

    fake_wh = _fake_wheelhouse(tmp_path / 'fake-wheels')
    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(ROOT / 'tools' / 'build_installer.py'),
         '--skip-host', '--with-wheels', '--wheelhouse-dir', str(fake_wh),
         '--version', '0.0.0-isolate', '--output-dir', str(dist)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / 'AgentBench-Setup-0.0.0-isolate-win-x64.exe'
    portable = dist / 'AgentBench-0.0.0-isolate-win-x64.zip'
    with ZipFile(portable) as archive:
        copied_manifest = archive.read('install-manifest.json').decode('utf-8')
    fake_trap = tmp_path / 'fake-python-trap.txt'
    fake_python = _compile_fake_python(tmp_path / 'fake-python-build', trap=fake_trap)
    manifests = {
        'malformed': '{"app": "Agent Bench", "version": ',
        'forged': json.dumps({
            'app': 'Agent Bench', 'version': '9.9.9',
            'releaseRepo': 'huangzisheng999-afk/Agent-bench-hub',
            'forged': True,
        }),
        'copied': copied_manifest,
    }
    env_base = os.environ.copy()
    env_base['PIP_NO_INDEX'] = '1'

    for label, manifest_text in manifests.items():
        target = tmp_path / f'wrong-{label}'
        scripts = target / '.venv' / 'Scripts'
        scripts.mkdir(parents=True)
        shutil.copy2(fake_python, scripts / 'python.exe')
        shutil.copy2(fake_python, scripts / 'pythonw.exe')
        (target / '.venv' / 'old-marker.txt').write_text('keep venv', encoding='utf-8')
        (target / 'notes.txt').write_text('keep notes', encoding='utf-8')
        (target / 'run_demo.py').write_text('print("keep script")\n', encoding='utf-8')
        (target / 'install-manifest.json').write_text(manifest_text, encoding='utf-8')
        before = _snapshot_regular_files(target)
        desktop = tmp_path / f'desktop-{label}'
        env = env_base.copy()
        run = subprocess.run(
            [str(setup), '--quiet', '--install-dir', str(target),
             '--shortcut-dir', str(desktop), '--no-launch'],
            cwd=str(tmp_path), capture_output=True, text=True, timeout=300, env=env,
        )
        assert run.returncode == 0, (
            f'{label}: ' + run.stdout + '\n' + run.stderr +
            _read_optional_text(target / 'install-error.log'))
        assert not fake_trap.exists(), f'{label}: executed untrusted interpreter in existing directory'
        assert _snapshot_regular_files(target) == before
        assert not (target / 'install-info.json').exists()
        assert not (target / 'install-error.log').exists()
        isolated_dirs = sorted(tmp_path.glob(f'{target.name}-isolated-*'))
        assert len(isolated_dirs) == 1, isolated_dirs
        new_dir = isolated_dirs[0]
        info = json.loads((new_dir / 'install-info.json').read_text('utf-8'))
        assert info['isolated'] is True
        assert Path(info['installDir']).resolve() == new_dir.resolve()
        assert Path(info['requestedInstallDir']).resolve() == target.resolve()
        shortcut = Path(info['shortcut'])
        assert shortcut.is_file()
        readback = installer_support.read_shortcut(shortcut)
        assert Path(readback['target']).resolve() == (
            new_dir / '.venv' / 'Scripts' / 'pythonw.exe').resolve()
        verify = subprocess.run(
            [str(new_dir / '.venv' / 'Scripts' / 'python.exe'), '-X', 'utf8', '-c',
             'import sys, struct, importlib.metadata as m; '
             'import fastapi, uvicorn, websockets, PIL, psutil, win32cred; '
             'print(sys.version_info[:2]); print(struct.calcsize("P") * 8); '
             'print(m.version("fastapi"), m.version("Pillow"), m.version("psutil"))'],
            cwd=str(new_dir), capture_output=True, text=True, timeout=60,
        )
        assert verify.returncode == 0, verify.stdout + '\n' + verify.stderr
        assert verify.stdout.splitlines() == [
            '(3, 14)', '64', '0.168.3 13.0.0 7.2.2']

    app_link = tmp_path / 'existing-with-venv-junction'
    (app_link / 'web').mkdir(parents=True)
    (app_link / 'notes.txt').write_text('keep notes', encoding='utf-8')
    (app_link / 'run_demo.py').write_text('print("keep script")\n', encoding='utf-8')
    (app_link / 'install-manifest.json').write_text(copied_manifest, encoding='utf-8')
    (app_link / 'web' / 'app.js').write_text('// keep js\n', encoding='utf-8')
    external_venv = tmp_path / 'external-venv'
    (external_venv / 'Scripts').mkdir(parents=True)
    shutil.copy2(fake_python, external_venv / 'Scripts' / 'python.exe')
    (external_venv / 'keep.txt').write_text('external venv data', encoding='utf-8')
    link = app_link / '.venv'
    before = _snapshot_regular_files(app_link, skip_venv_link=True)
    desktop = tmp_path / 'desktop-venv-junction'
    env = env_base.copy()
    _make_junction(link, external_venv)
    try:
        run = subprocess.run(
            [str(setup), '--quiet', '--install-dir', str(app_link),
             '--shortcut-dir', str(desktop), '--no-launch'],
            cwd=str(tmp_path), capture_output=True, text=True, timeout=300, env=env,
        )
        assert run.returncode == 0, run.stdout + '\n' + run.stderr
        assert not fake_trap.exists(), 'installer followed .venv junction and executed its interpreter'
        assert link.is_dir()
        assert (external_venv / 'keep.txt').read_text('utf-8') == 'external venv data'
        assert _snapshot_regular_files(app_link, skip_venv_link=True) == before
        isolated_dirs = sorted(tmp_path.glob('existing-with-venv-junction-isolated-*'))
        assert len(isolated_dirs) == 1
        new_dir = isolated_dirs[0]
        assert (new_dir / '.venv' / 'Scripts' / 'python.exe').is_file()
        info = json.loads((new_dir / 'install-info.json').read_text('utf-8'))
        assert info['isolated'] is True
        assert Path(info['requestedInstallDir']).resolve() == app_link.resolve()
        readback = installer_support.read_shortcut(Path(info['shortcut']))
        assert Path(readback['target']).resolve() == (
            new_dir / '.venv' / 'Scripts' / 'pythonw.exe').resolve()
    finally:
        _remove_junction(link)
        assert external_venv.is_dir() and (external_venv / 'keep.txt').is_file()
    assert not fake_trap.exists()
    _assert_fake_trap_control(fake_python, fake_trap)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_installer_isolates_cwd_and_python_import_pollution(tmp_path):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    fake_wh = _fake_wheelhouse(tmp_path / 'fake-wheels')
    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(ROOT / 'tools' / 'build_installer.py'),
         '--skip-host', '--with-wheels', '--wheelhouse-dir', str(fake_wh),
         '--version', '0.0.0-pollution', '--output-dir', str(dist)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / 'AgentBench-Setup-0.0.0-pollution-win-x64.exe'

    polluted = tmp_path / 'polluted-cwd'
    polluted.mkdir()
    pollution_trap = tmp_path / 'pollution-trap.txt'
    poison = (
        'from pathlib import Path\n'
        f'trap = Path({str(pollution_trap)!r})\n'
        'with trap.open("a", encoding="utf-8") as handle:\n'
        '    handle.write("module pollution imported\\n")\n'
    )
    control_dir = tmp_path / 'pollution-control'
    control_dir.mkdir()
    (control_dir / 'sitecustomize.py').write_text(poison, encoding='utf-8')
    control = subprocess.run(
        [sys.executable, '-X', 'utf8', '-c', 'pass'], cwd=str(control_dir),
        env={**_minimal_control_env(), 'PYTHONPATH': str(control_dir)},
        capture_output=True, text=True, timeout=60)
    assert control.returncode == 0, control.stdout + '\n' + control.stderr
    assert pollution_trap.is_file(), 'polluted module trap must work without inherited environment variables'
    assert 'module pollution imported' in pollution_trap.read_text('utf-8')
    pollution_trap.unlink()
    for name in ('sitecustomize.py', 'usercustomize.py', 'struct.py', 'json.py'):
        (polluted / name).write_text(poison, encoding='utf-8')
    (polluted / 'startup.py').write_text(poison, encoding='utf-8')
    (polluted / 'keep.txt').write_text('polluted cwd data', encoding='utf-8')
    polluted_before = _snapshot_regular_files(polluted)

    target = tmp_path / 'fresh-polluted'
    desktop = tmp_path / 'desktop-polluted'
    env = os.environ.copy()
    env['PIP_NO_INDEX'] = '1'
    env['PYTHONPATH'] = str(polluted)
    env['PYTHONSTARTUP'] = str(polluted / 'startup.py')
    env['PYTHONUSERBASE'] = str(polluted / 'userbase')
    env['PYTHONPYCACHEPREFIX'] = str(polluted / 'pycache')
    run = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(target),
         '--shortcut-dir', str(desktop), '--no-launch'],
        cwd=str(polluted), capture_output=True, text=True, timeout=300, env=env,
    )
    assert run.returncode == 0, (
        run.stdout + '\n' + run.stderr +
        _read_optional_text(target / 'install-error.log'))
    assert not pollution_trap.exists(), 'installer imported modules from an untrusted working directory or PYTHON* env'
    assert _snapshot_regular_files(polluted) == polluted_before
    info = json.loads((target / 'install-info.json').read_text('utf-8'))
    assert info['isolated'] is False
    assert Path(info['installDir']).resolve() == target.resolve()
    shortcut = desktop / 'Agent Bench.lnk'
    readback = installer_support.read_shortcut(shortcut)
    assert Path(readback['target']).resolve() == (
        target / '.venv' / 'Scripts' / 'pythonw.exe').resolve()
    assert Path(readback['workingDirectory']).resolve() == target.resolve()
    verify = subprocess.run(
        [str(target / '.venv' / 'Scripts' / 'python.exe'), '-I', '-X', 'utf8', '-c',
         'import sys, struct, pathlib, importlib.metadata as m; '
         'import fastapi, uvicorn, websockets, PIL, psutil, win32cred; '
         'print(pathlib.Path(sys.executable).resolve()); '
         'print(sys.version_info[:2]); print(struct.calcsize("P") * 8); '
         'print(m.version("fastapi"), m.version("Pillow"), m.version("psutil"))'],
        cwd=str(target), capture_output=True, text=True, timeout=60,
    )
    assert verify.returncode == 0, verify.stdout + '\n' + verify.stderr
    lines = verify.stdout.splitlines()
    assert Path(lines[0]).resolve() == (target / '.venv' / 'Scripts' / 'python.exe').resolve()
    assert lines[1:] == ['(3, 14)', '64', '0.168.3 13.0.0 7.2.2']
    assert not pollution_trap.exists()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_installer_ignores_untrusted_path_launcher_deep_and_explicit_old_interpreters(tmp_path):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    fake_trap = tmp_path / 'fake-python-trap.txt'
    fake_python = _compile_fake_python(tmp_path / 'fake-python-build', trap=fake_trap)
    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(ROOT / 'tools' / 'build_installer.py'),
         '--skip-host', '--version', '0.0.0-old-env', '--output-dir', str(dist)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / 'AgentBench-Setup-0.0.0-old-env-win-x64.exe'
    runner_cwd = tmp_path / 'independent-runner-cwd'
    runner_cwd.mkdir()
    case_root = tmp_path / 'install-cases'
    case_root.mkdir()
    env_root = tmp_path / 'old-environments'
    env_root.mkdir()

    def make_old(label: str, deep: bool = False) -> tuple[Path, Path]:
        if deep:
            old_dir = env_root / f'deep-{label}'
            candidate_dir = old_dir.joinpath('l1', 'l2', 'l3', 'l4', 'l5')
            candidate_dir.mkdir(parents=True)
            (old_dir / 'pyvenv.cfg').write_text('home = fake-deep-old-python\n', encoding='utf-8')
        else:
            old_dir = env_root / f'old-{label}'
            candidate_dir = old_dir / '.venv' / 'Scripts'
            candidate_dir.mkdir(parents=True)
            (old_dir / '.venv' / 'pyvenv.cfg').write_text('home = fake-old-python\n', encoding='utf-8')
        python_exe = candidate_dir / 'python.exe'
        shutil.copy2(fake_python, python_exe)
        shutil.copy2(fake_python, candidate_dir / 'pythonw.exe')
        (old_dir / 'run_demo.py').write_text('print("old install script")\n', encoding='utf-8')
        (old_dir / 'install-manifest.json').write_text(
            '{"app": "Agent Bench", "version": "0.0.1", "releaseRepo": "forged"}',
            encoding='utf-8')
        (old_dir / 'keep.txt').write_text(f'old {label} data', encoding='utf-8')
        return old_dir, python_exe

    env_base = os.environ.copy()
    env_base['PIP_NO_INDEX'] = '1'

    def run_skip_install(label: str, target: Path, env_extra: dict[str, str],
                         extra_args: list[str], expect_isolated: bool) -> Path:
        desktop = case_root / f'desktop-{label}'
        env = env_base.copy()
        env.update(env_extra)
        target_existed = target.exists()
        before = _snapshot_regular_files(target) if target_existed else {}
        run = subprocess.run(
            [str(setup), '--quiet', '--install-dir', str(target),
             '--shortcut-dir', str(desktop), '--no-launch', '--skip-deps', *extra_args],
            cwd=str(runner_cwd), capture_output=True, text=True, timeout=180, env=env,
        )
        assert run.returncode == 0, (
            f'{label}: ' + run.stdout + '\n' + run.stderr +
            _read_optional_text(target / 'install-error.log'))
        assert not fake_trap.exists(), f'{label}: installer probed or ran an untrusted old interpreter'
        if target_existed:
            assert _snapshot_regular_files(target) == before
        if expect_isolated:
            isolated_dirs = sorted(target.parent.glob(f'{target.name}-isolated-*'))
            assert len(isolated_dirs) == 1, f'{label}: {isolated_dirs}'
            install_dir = isolated_dirs[0]
        else:
            install_dir = target
        info = json.loads((install_dir / 'install-info.json').read_text('utf-8'))
        assert info['isolated'] is expect_isolated
        assert Path(info['installDir']).resolve() == install_dir.resolve()
        assert Path(info['requestedInstallDir']).resolve() == target.resolve()
        readback = installer_support.read_shortcut(Path(info['shortcut']))
        target_exe = Path(readback['target']).resolve()
        assert target_exe.is_file()
        assert not installer_support._paths_equal_or_under(target_exe, target)
        assert 'run_demo.py' in readback['arguments'] and '--installed' in readback['arguments']
        assert '--demo' not in readback['arguments']
        assert Path(readback['workingDirectory']).resolve() == install_dir.resolve()
        return install_dir

    system_root = os.environ.get('SystemRoot', r'C:\Windows')
    system_path = os.pathsep.join([system_root + r'\System32', system_root])

    old_other, _ = make_old('other')
    old_other_before = _snapshot_regular_files(old_other)
    fake_bin = env_root / 'fake-path-bin'
    fake_bin.mkdir()
    shutil.copy2(fake_python, fake_bin / 'python.exe')
    shutil.copy2(fake_python, fake_bin / 'py.exe')
    fake_bin_before = _snapshot_regular_files(fake_bin)
    fresh = case_root / 'fresh-with-untrusted-path'
    run_skip_install(
        'fresh-untrusted-path', fresh,
        {'PATH': os.pathsep.join(
            [str(fake_bin), str(old_other / '.venv' / 'Scripts'), system_path]),
         'VIRTUAL_ENV': str(old_other / '.venv'),
         'WINDIR': str(fake_bin)},
        [], expect_isolated=False,
    )
    assert _snapshot_regular_files(old_other) == old_other_before
    assert _snapshot_regular_files(fake_bin) == fake_bin_before

    old_path, _ = make_old('path')
    old_path_before = _snapshot_regular_files(old_path)
    run_skip_install(
        'old-path-target', old_path,
        {'PATH': str(old_path / '.venv' / 'Scripts') + os.pathsep + system_path,
         'VIRTUAL_ENV': str(old_path / '.venv')},
        [], expect_isolated=True,
    )
    assert _snapshot_regular_files(old_path) == old_path_before

    old_explicit, old_explicit_python = make_old('explicit')
    old_explicit_before = _snapshot_regular_files(old_explicit)
    run_skip_install(
        'old-explicit', old_explicit,
        {'PATH': str(old_explicit / '.venv' / 'Scripts') + os.pathsep + system_path},
        ['--python', str(old_explicit_python)],
        expect_isolated=True,
    )
    assert _snapshot_regular_files(old_explicit) == old_explicit_before

    old_deep, old_deep_python = make_old('deep', deep=True)
    old_deep_before = _snapshot_regular_files(old_deep)
    run_skip_install(
        'old-deep-explicit', case_root / 'fresh-deep-explicit',
        {'PATH': str(old_deep_python.parent) + os.pathsep + system_path},
        ['--python', str(old_deep_python)], expect_isolated=False,
    )
    assert _snapshot_regular_files(old_deep) == old_deep_before
    run_skip_install(
        'old-deep-path', case_root / 'fresh-deep-path',
        {'PATH': str(old_deep_python.parent) + os.pathsep + system_path},
        [], expect_isolated=False,
    )
    assert _snapshot_regular_files(old_deep) == old_deep_before
    assert not fake_trap.exists()
    _assert_fake_trap_control(fake_python, fake_trap)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_installer_shortcut_protection_isolates_unknown_and_rejects_unsafe_dirs(tmp_path):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(ROOT / 'tools' / 'build_installer.py'),
         '--skip-host', '--version', '0.0.0-shortcut-guard', '--output-dir', str(dist)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / 'AgentBench-Setup-0.0.0-shortcut-guard-win-x64.exe'
    env = os.environ.copy()
    env['PIP_NO_INDEX'] = '1'

    desktop = tmp_path / 'desktop-unknown'
    desktop.mkdir()
    unknown = desktop / 'Agent Bench.lnk'
    unknown_bytes = b'unknown shortcut-name occupant'
    unknown.write_bytes(unknown_bytes)
    target = tmp_path / 'installed-unknown-shortcut'
    run = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(target),
         '--shortcut-dir', str(desktop), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
    )
    assert run.returncode == 0, run.stdout + '\n' + run.stderr
    assert unknown.read_bytes() == unknown_bytes
    alternate = desktop / 'Agent Bench (2).lnk'
    assert alternate.is_file()
    assert not list(desktop.glob('.AgentBench-*.lnk'))
    alternate_bytes = alternate.read_bytes()
    info = json.loads((target / 'install-info.json').read_text('utf-8'))
    assert Path(info['shortcut']).resolve() == alternate.resolve()
    readback = installer_support.read_shortcut(alternate)
    assert Path(readback['target']).is_file()
    assert 'run_demo.py' in readback['arguments'] and '--installed' in readback['arguments']
    assert '--demo' not in readback['arguments']
    assert Path(readback['workingDirectory']).resolve() == target.resolve()
    target_again = tmp_path / 'installed-unknown-shortcut-again'
    run = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(target_again),
         '--shortcut-dir', str(desktop), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
    )
    assert run.returncode == 0, run.stdout + '\n' + run.stderr
    assert unknown.read_bytes() == unknown_bytes
    assert alternate.read_bytes() == alternate_bytes
    assert sorted(path.name for path in desktop.glob('*.lnk')) == [
        'Agent Bench (2).lnk', 'Agent Bench (3).lnk', 'Agent Bench.lnk']
    info_again = json.loads((target_again / 'install-info.json').read_text('utf-8'))
    assert Path(info_again['shortcut']).resolve() == (desktop / 'Agent Bench (3).lnk').resolve()
    readback_again = installer_support.read_shortcut(desktop / 'Agent Bench (3).lnk')
    assert Path(readback_again['workingDirectory']).resolve() == target_again.resolve()

    real_desktop_parent = tmp_path / 'real-desktop-parent'
    real_desktop_parent.mkdir()
    (real_desktop_parent / 'keep.txt').write_text('desktop parent data', encoding='utf-8')
    real_before = _snapshot_regular_files(real_desktop_parent)
    desktop_link = tmp_path / 'desktop-parent-junction'
    _make_junction(desktop_link, real_desktop_parent)
    try:
        target_link = tmp_path / 'install-rejected-shortcut-junction'
        run = subprocess.run(
            [str(setup), '--quiet', '--install-dir', str(target_link),
             '--shortcut-dir', str(desktop_link / 'Desktop'), '--no-launch', '--skip-deps'],
            cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
        )
        assert run.returncode != 0
        assert not target_link.exists()
        assert _snapshot_regular_files(real_desktop_parent) == real_before
        assert not (real_desktop_parent / 'Desktop').exists()
    finally:
        _remove_junction(desktop_link)

    overlap_target = tmp_path / 'overlap-shortcut-install'
    run = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(overlap_target),
         '--shortcut-dir', str(overlap_target), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
    )
    assert run.returncode != 0
    assert not overlap_target.exists()
    assert not list(tmp_path.glob('overlap-shortcut-install-isolated-*'))

    desktop_preflight = tmp_path / 'desktop-alt-junction-preflight'
    desktop_preflight.mkdir()
    canonical = desktop_preflight / 'Agent Bench.lnk'
    canonical.write_bytes(b'canonical occupied shortcut')
    junction_parent = tmp_path / 'alt-junction-parent'
    junction_parent.mkdir()
    (junction_parent / 'keep.txt').write_text('junction target data', encoding='utf-8')
    junction_parent_before = _snapshot_regular_files(junction_parent)
    alt_junction = desktop_preflight / 'Agent Bench (2).lnk'
    _make_junction(alt_junction, junction_parent)
    try:
        preflight_desktop_before = _snapshot_regular_files(desktop_preflight, skip_junction_names={'Agent Bench (2).lnk'})
        target_preflight = tmp_path / 'install-alt-shortcut-junction-rejected'
        run = subprocess.run(
            [str(setup), '--quiet', '--install-dir', str(target_preflight),
             '--shortcut-dir', str(desktop_preflight), '--no-launch', '--skip-deps'],
            cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
        )
        assert run.returncode != 0
        assert not target_preflight.exists()
        assert canonical.read_bytes() == b'canonical occupied shortcut'
        assert _snapshot_regular_files(desktop_preflight, skip_junction_names={'Agent Bench (2).lnk'}) == preflight_desktop_before
        assert _snapshot_regular_files(junction_parent) == junction_parent_before
        assert not list(tmp_path.glob('install-alt-shortcut-junction-rejected-isolated-*'))
    finally:
        _remove_junction(alt_junction)

    desktop_forged = tmp_path / 'desktop-forged-friendly'
    desktop_forged.mkdir()
    forged_path = desktop_forged / 'Agent Bench.lnk'
    other_root = tmp_path / 'forged-other-root'
    other_root.mkdir()
    installer_support._create_shortcut_powershell(forged_path, {
        'target': str(installer_support._python_launcher()),
        'arguments': '-c "run_demo.py --demo"',
        'workingDirectory': str(other_root),
        'description': 'Agent Bench · forged friendly shortcut',
        'icon': str(installer_support._python_launcher()),
    })
    forged_bytes = forged_path.read_bytes()
    target_forged = tmp_path / 'install-forged-shortcut-neighbor'
    run = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(target_forged),
         '--shortcut-dir', str(desktop_forged), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
    )
    assert run.returncode == 0, run.stdout + '\n' + run.stderr
    assert forged_path.read_bytes() == forged_bytes
    forged_actual = desktop_forged / 'Agent Bench (2).lnk'
    assert forged_actual.is_file()
    info_forged = json.loads((target_forged / 'install-info.json').read_text('utf-8'))
    assert Path(info_forged['shortcut']).resolve() == forged_actual.resolve()
    readback_forged = installer_support.read_shortcut(forged_actual)
    assert Path(readback_forged['workingDirectory']).resolve() == target_forged.resolve()
    assert 'run_demo.py' in readback_forged['arguments'] and '--installed' in readback_forged['arguments']
    assert '--demo' not in readback_forged['arguments']


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_installer_rejects_ancestor_junction_root_junction_and_file_target(tmp_path):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(ROOT / 'tools' / 'build_installer.py'),
         '--skip-host', '--version', '0.0.0-reject', '--output-dir', str(dist)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / 'AgentBench-Setup-0.0.0-reject-win-x64.exe'
    fake_trap = tmp_path / 'fake-python-trap.txt'
    fake_python = _compile_fake_python(tmp_path / 'fake-python-build', trap=fake_trap)
    env_base = os.environ.copy()
    env_base['PIP_NO_INDEX'] = '1'

    real_parent = tmp_path / 'real-parent'
    target = real_parent / 'app'
    scripts = target / '.venv' / 'Scripts'
    scripts.mkdir(parents=True)
    shutil.copy2(fake_python, scripts / 'python.exe')
    (target / 'notes.txt').write_text('keep notes', encoding='utf-8')
    (target / 'run_demo.py').write_text('print("keep script")\n', encoding='utf-8')
    before = _snapshot_regular_files(target)
    link_parent = tmp_path / 'link-parent'
    desktop = tmp_path / 'desktop-ancestor'
    env = env_base.copy()
    _make_junction(link_parent, real_parent)
    try:
        run = subprocess.run(
            [str(setup), '--quiet', '--install-dir', str(link_parent / 'app'),
             '--shortcut-dir', str(desktop), '--no-launch'],
            cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
        )
        assert run.returncode != 0
        assert not fake_trap.exists(), 'installer passed through an ancestor junction'
        assert _snapshot_regular_files(target) == before
        assert sorted(path.name for path in real_parent.iterdir()) == ['app']
        assert not (desktop / 'Agent Bench.lnk').exists()
        assert not (target / 'install-info.json').exists()
    finally:
        _remove_junction(link_parent)

    real_root = tmp_path / 'real-root'
    (real_root / '.venv' / 'Scripts').mkdir(parents=True)
    shutil.copy2(fake_python, real_root / '.venv' / 'Scripts' / 'python.exe')
    (real_root / 'notes.txt').write_text('keep root notes', encoding='utf-8')
    root_before = _snapshot_regular_files(real_root)
    root_junction = tmp_path / 'root-junction'
    desktop = tmp_path / 'desktop-root'
    _make_junction(root_junction, real_root)
    try:
        run = subprocess.run(
            [str(setup), '--quiet', '--install-dir', str(root_junction),
             '--shortcut-dir', str(desktop), '--no-launch'],
            cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
        )
        assert run.returncode != 0
        assert not fake_trap.exists(), 'installer treated a root junction as an install directory'
        assert _snapshot_regular_files(real_root) == root_before
        assert sorted(path.name for path in tmp_path.glob('root-junction-isolated-*')) == []
        assert not (desktop / 'Agent Bench.lnk').exists()
    finally:
        _remove_junction(root_junction)

    file_target = tmp_path / 'existing-file-target.txt'
    file_target.write_bytes(b'precious existing file')
    desktop = tmp_path / 'desktop-file'
    run = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(file_target),
         '--shortcut-dir', str(desktop), '--no-launch'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
    )
    assert run.returncode != 0
    assert not fake_trap.exists()
    assert file_target.read_bytes() == b'precious existing file'
    assert not list(tmp_path.glob('existing-file-target.txt-isolated-*'))
    assert not (desktop / 'Agent Bench.lnk').exists()

    protected_old = tmp_path / 'protected-old-install'
    protected_old.mkdir()
    (protected_old / 'keep.txt').write_text('protected installed root', encoding='utf-8')
    protected_desktop = protected_old / 'Desktop'
    protected_before = _snapshot_regular_files(protected_old)
    run = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(protected_old),
         '--shortcut-dir', str(protected_desktop), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180, env=env,
    )
    assert run.returncode != 0
    assert not fake_trap.exists()
    assert _snapshot_regular_files(protected_old) == protected_before
    assert not protected_desktop.exists()
    assert not list(tmp_path.glob('protected-old-install-isolated-*'))
    assert not fake_trap.exists()
    _assert_fake_trap_control(fake_python, fake_trap)

@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_build_installer_and_silent_install_with_shortcut(tmp_path, monkeypatch):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(ROOT / 'tools' / 'build_installer.py'),
         '--skip-host', '--version', '0.0.0-test', '--output-dir', str(dist)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / 'AgentBench-Setup-0.0.0-test-win-x64.exe'
    portable = dist / 'AgentBench-0.0.0-test-win-x64.zip'
    sums = dist / 'SHA256SUMS.txt'
    assert setup.is_file() and setup.stat().st_size > 1024
    assert portable.is_file() and portable.stat().st_size > 1024
    assert sums.is_file()
    for line in sums.read_text(encoding='utf-8').splitlines():
        digest, name = line.split('  ', 1)
        assert hashlib.sha256((dist / name).read_bytes()).hexdigest() == digest

    from zipfile import ZipFile
    with ZipFile(portable) as archive:
        names = set(archive.namelist())
    for required in ('run_demo.py', 'backend_server.py', 'installer_support.py', 'version.py',
                     'requirements.txt', 'web/index.html', 'web/app.js', 'app/bench_core.py',
                     'app/data/shared_detector.bin', 'host/build.ps1', 'AgentBench.ico',
                     'install-manifest.json'):
        assert required in names

    install_dir = tmp_path / 'installed'
    desktop_dir = tmp_path / 'desktop'
    installer = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(install_dir),
         '--shortcut-dir', str(desktop_dir), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180,
    )
    error_log = install_dir / 'install-error.log'
    assert installer.returncode == 0, (
        f'installer failed rc={installer.returncode}\n' +
        (error_log.read_text('utf-8') if error_log.is_file() else '') + '\n' +
        installer.stdout + installer.stderr)
    for relative in ('run_demo.py', 'backend_server.py', 'requirements.txt', 'AgentBench.ico',
                     'web/index.html', 'app/bench_core.py', 'install-manifest.json',
                     'install-info.json', 'host/build.ps1'):
        assert (install_dir / relative).is_file(), relative
    manifest = json.loads((install_dir / 'install-manifest.json').read_text('utf-8'))
    assert manifest['version'] == '0.0.0-test'

    shortcut = desktop_dir / 'Agent Bench.lnk'
    assert shortcut.is_file()
    readback = installer_support.read_shortcut(shortcut)
    assert Path(readback['target']).is_file()
    assert 'run_demo.py' in readback['arguments'] and '--installed' in readback['arguments']
    assert '--demo' not in readback['arguments']
    assert Path(readback['workingDirectory']).resolve() == install_dir.resolve()
    assert readback['iconLocation'].lower().startswith(str(install_dir / 'AgentBench.ico').lower())

    info = json.loads((install_dir / 'install-info.json').read_text('utf-8'))
    assert Path(info['installDir']).resolve() == install_dir.resolve()
    assert Path(info['shortcut']).resolve() == shortcut.resolve()
    status = installer_support.shortcut_status(install_dir, desktop_dir)
    assert status['path'] == str(shortcut.resolve())
    assert status['exists'] is True

    # An existing instance from the same install directory must survive the
    # shortcut-launch verification cleanup (only newly launched PIDs are owned).
    existing_port = _free_port()
    existing_env = os.environ.copy()
    existing_env['AGENT_BENCH_PORT'] = str(existing_port)
    existing_env['AGENT_BENCH_NO_BROWSER'] = '1'
    existing = subprocess.Popen(
        [sys.executable, '-X', 'utf8', str(install_dir / 'run_demo.py'), '--demo', '--browser'],
        cwd=str(install_dir), env=existing_env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                with opener.open(f'http://127.0.0.1:{existing_port}/api/ready', timeout=1) as response:
                    if response.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        else:
            raise AssertionError('existing Agent Bench instance did not start')
        _verify_shortcut_launches_ui(shortcut, install_dir, monkeypatch)
        assert existing.poll() is None, 'shortcut verification terminated an existing instance'
        with opener.open(f'http://127.0.0.1:{existing_port}/api/ready', timeout=2) as response:
            assert response.status == 200
    finally:
        if existing.poll() is None:
            existing.terminate()
            try:
                existing.wait(timeout=5)
            except subprocess.TimeoutExpired:
                existing.kill()
                existing.wait(timeout=3)

    # Resolve the shortcut target and run the installed app's actual health check.
    smoke = subprocess.run(
        [readback['target'], '-X', 'utf8', str(install_dir / 'run_demo.py'), '--smoke'],
        cwd=readback['workingDirectory'], capture_output=True, text=True, timeout=30,
    )
    assert smoke.returncode == 0, smoke.stdout + '\n' + smoke.stderr


def test_python_launcher_prefers_bundled_embedded_python(tmp_path):
    bundled = tmp_path / 'python'
    bundled.mkdir(parents=True)
    venv = tmp_path / '.venv' / 'Scripts'
    venv.mkdir(parents=True)
    bundled_pyw = bundled / 'pythonw.exe'
    venv_pyw = venv / 'pythonw.exe'
    bundled_pyw.write_bytes(b'MZ')
    venv_pyw.write_bytes(b'MZ')
    assert installer_support._python_launcher(tmp_path) == bundled_pyw


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows installer test')
def test_installer_setup_gui_contract_and_non_system_drive_validation(tmp_path):
    csc = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        pytest.skip('No .NET Framework 4.8 C# compiler')
    source_text = (ROOT / 'installer' / 'AgentBenchInstaller.cs').read_text('utf-8')
    assert 'class SetupForm' in source_text
    assert 'FolderBrowserDialog' in source_text
    assert 'GetAvailableDrives' in source_text
    assert 'Checked = !_options.NoShortcut' in source_text
    assert 'SHChangeNotify' in source_text
    assert 'NotifyShellShortcutCreated' in source_text

    dist = tmp_path / 'dist'
    build = subprocess.run(
        [sys.executable, '-X', 'utf8', str(ROOT / 'tools' / 'build_installer.py'),
         '--skip-host', '--version', '0.0.0-drives', '--output-dir', str(dist)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + '\n' + build.stderr
    setup = dist / 'AgentBench-Setup-0.0.0-drives-win-x64.exe'

    desktop_dir = tmp_path / 'desktop-invalid'
    # Reject drive root directly
    root_drive = Path(tmp_path.anchor)
    bad_root = subprocess.run(
        [str(setup), '--quiet', '--install-dir', str(root_drive),
         '--shortcut-dir', str(desktop_dir), '--no-launch', '--skip-deps'],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=60,
    )
    assert bad_root.returncode != 0
    assert not desktop_dir.exists()

    # Reject non-existent drive letter cleanly without creating shortcut
    missing_letter = next((ch for ch in 'ZYXWVUTSRQPONMLKJ' if not Path(f'{ch}:\\').exists()), None)
    if missing_letter:
        bad_drive = subprocess.run(
            [str(setup), '--quiet', '--install-dir', f'{missing_letter}:\\AgentBench',
             '--shortcut-dir', str(desktop_dir), '--no-launch', '--skip-deps'],
            cwd=str(tmp_path), capture_output=True, text=True, timeout=60,
        )
        assert bad_drive.returncode != 0
        assert not desktop_dir.exists()

    # Cross-drive install when repo lives on a non-system drive (e.g. D:) while desktop is on system drive (C:)
    sys_drive = os.environ.get('SystemDrive', 'C:').upper()
    if ROOT.drive and ROOT.drive.upper() != sys_drive:
        import tempfile
        (ROOT / 'build').mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='agent-bench-nonsys-', dir=str(ROOT / 'build')) as nonsys_tmp:
            nonsys_target = Path(nonsys_tmp) / 'AgentBench'
            cross_desktop = tmp_path / 'desktop-cross-drive'
            cross = subprocess.run(
                [str(setup), '--quiet', '--install-dir', str(nonsys_target),
                 '--shortcut-dir', str(cross_desktop), '--no-launch', '--skip-deps'],
                cwd=str(tmp_path), capture_output=True, text=True, timeout=180,
            )
            assert cross.returncode == 0, cross.stdout + '\n' + cross.stderr
            assert (nonsys_target / 'run_demo.py').is_file()
            shortcut = cross_desktop / 'Agent Bench.lnk'
            assert shortcut.is_file()
            readback = installer_support.read_shortcut(shortcut)
            assert Path(readback['workingDirectory']).resolve() == nonsys_target.resolve()
            assert '--installed' in readback['arguments']
            info = json.loads((nonsys_target / 'install-info.json').read_text('utf-8'))
            assert Path(info['installDir']).resolve() == nonsys_target.resolve()
            assert Path(info['shortcut']).resolve() == shortcut.resolve()


def test_verify_release_artifacts_allows_upstream_ci_home_in_prebuilt_pyd_only(tmp_path, monkeypatch):
    from zipfile import ZipFile

    spec = importlib.util.spec_from_file_location('build_installer_mod', ROOT / 'tools' / 'build_installer.py')
    assert spec is not None and spec.loader is not None
    build_installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_installer)

    fake_home = str(tmp_path / 'runneradmin-profile')
    monkeypatch.setenv('USERPROFILE', fake_home)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: Path(fake_home)))

    def _make_bundle(name: str, extra_entries: dict[str, bytes]):
        setup = tmp_path / f'{name}.exe'
        portable = tmp_path / f'{name}.zip'
        checksums = tmp_path / f'{name}.SHA256SUMS.txt'
        setup.write_bytes(b'MZ-stub-installer')
        required = {
            'install-manifest.json': json.dumps({'version': APP_VERSION, 'embeddedPython': False}).encode('utf-8'),
            'run_demo.py': b'print("ok")\n',
            'backend_server.py': b'pass\n',
            'app/agent_registry.py': b'pass\n',
            'app/bench_core.py': b'pass\n',
            'app/tls_http.py': b'pass\n',
            'app/agent_discovery/__init__.py': b'pass\n',
            'app/agent_discovery/resolver.py': b'pass\n',
            'app/agent_discovery/validation.py': b'pass\n',
            'app/agent_discovery/catalog.py': b'pass\n',
            'web/index.html': b'<!doctype html>',
            'web/app.js': b'// ok',
            'web/discovery.js': b'// ok',
            'requirements.txt': b'fastapi\n',
            'version.py': f'APP_VERSION = "{APP_VERSION}"\n'.encode('utf-8'),
        }
        required.update(extra_entries)
        with ZipFile(portable, 'w') as zf:
            for arc, payload in required.items():
                zf.writestr(arc, payload)
        checksums.write_text(
            f'{build_installer._sha256(setup)}  {setup.name}\n'
            f'{build_installer._sha256(portable)}  {portable.name}\n',
            encoding='utf-8',
            newline='\n',
        )
        return setup, portable, checksums

    fake_home_bytes = fake_home.encode('utf-8')
    # Upstream prebuilt PyPI .pyd / NumPy wheel build metadata carrying generic CI runneradmin profile must pass.
    setup, portable, checksums = _make_bundle('ok-upstream-pyd', {
        'python/Lib/site-packages/pydantic_core/_pydantic_core.cp314-win_amd64.pyd': (
            b'\x00' + fake_home_bytes + b'\\.cargo\\registry\\src\\pyo3\\src\\conversion.rs\x00'
        ),
        'python/Lib/site-packages/numpy-2.5.0.dist-info/DELVEWHEEL': (
            b'{"path": "' + fake_home_bytes.replace(b'\\', b'\\\\') + b'"}'
        ),
        'python/Lib/site-packages/numpy/__config__.py': (
            b'BUILD_DIR = r"' + fake_home_bytes + b'\\AppData\\Local\\Temp\\cibw"\n'
        ),
    })
    res = build_installer.verify_release_artifacts(
        setup, portable, checksums, expected_version=APP_VERSION, require_embedded_python=False)
    assert res['ok'] is True

    # Leaking USERPROFILE into any non-binary or app file must still fail.
    setup, portable, checksums = _make_bundle('bad-app-home-leak', {
        'app/leaked.py': b'HOME = r"' + fake_home_bytes + b'\\secret"\n',
    })
    with pytest.raises(SystemExit) as exc_info:
        build_installer.verify_release_artifacts(
            setup, portable, checksums, expected_version=APP_VERSION, require_embedded_python=False)
    assert 'app/leaked.py' in str(exc_info.value)

    # Leaking staging/repo path even into a .pyd binary must still fail.
    setup, portable, checksums = _make_bundle('bad-pyd-stage-leak', {
        'python/Lib/site-packages/foo/bar.pyd': b'\x00D:\\build\\agent-bench-stage-xyz\\foo\x00',
    })
    with pytest.raises(SystemExit) as exc_info:
        build_installer.verify_release_artifacts(
            setup, portable, checksums, expected_version=APP_VERSION, require_embedded_python=False)
    assert 'bar.pyd' in str(exc_info.value)
