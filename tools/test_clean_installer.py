"""Verify a built AgentBench-Setup.exe in an isolated zero-Python environment."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request


def verify_installer(setup_exe: Path) -> None:
    setup = setup_exe.resolve()
    if not setup.is_file():
        raise SystemExit(f'Installer not found: {setup}')

    with tempfile.TemporaryDirectory(prefix='bench-clean-e2e-') as tmp:
        root = Path(tmp)
        cwd_dir = root / 'launch-cwd'
        install_dir = root / 'AppInstall' / 'AgentBench'
        desktop_dir = root / 'Desktop'
        fake_user = root / 'CleanUser'
        fake_local = fake_user / 'AppData' / 'Local'
        fake_roaming = fake_user / 'AppData' / 'Roaming'
        fake_pf = root / 'EmptyProgramFiles'
        tdir = root / 'tmp'
        for folder in (cwd_dir, fake_local, fake_roaming, fake_pf, tdir):
            folder.mkdir(parents=True, exist_ok=True)

        sysroot = os.environ.get('SystemRoot', r'C:\Windows')
        zero_env = {
            'SystemRoot': sysroot,
            'WINDIR': sysroot,
            'SystemDrive': os.environ.get('SystemDrive', 'C:'),
            'ComSpec': os.path.join(sysroot, 'System32', 'cmd.exe'),
            'TEMP': str(tdir),
            'TMP': str(tdir),
            'USERPROFILE': str(fake_user),
            'LOCALAPPDATA': str(fake_local),
            'APPDATA': str(fake_roaming),
            'ProgramFiles': str(fake_pf),
            'PATH': f'{sysroot}\\System32;{sysroot}',
            'PATHEXT': '.COM;.EXE;.BAT;.CMD',
        }

        started = time.monotonic()
        res = subprocess.run(
            [str(setup), '--quiet', '--no-launch',
             '--install-dir', str(install_dir), '--shortcut-dir', str(desktop_dir)],
            cwd=str(cwd_dir), env=zero_env, capture_output=True, text=True, timeout=180,
        )
        elapsed = time.monotonic() - started
        err_log = install_dir / 'install-error.log'
        if res.returncode != 0:
            detail = err_log.read_text('utf-8', errors='replace') if err_log.is_file() else ''
            raise SystemExit(f'Clean install failed rc={res.returncode}\n{detail}\n{res.stdout}\n{res.stderr}')
        print(f'[1/4] Zero-Python silent install OK ({elapsed:.2f}s)')

        info = json.loads((install_dir / 'install-info.json').read_text('utf-8'))
        manifest = json.loads((install_dir / 'install-manifest.json').read_text('utf-8'))
        assert manifest.get('embeddedPython') is True, manifest
        assert Path(info['launchTarget']).resolve() == (install_dir / 'python' / 'pythonw.exe').resolve(), info
        assert not (install_dir / '.venv').exists(), 'Unexpected .venv when embedded Python is bundled'
        assert (desktop_dir / 'Agent Bench.lnk').is_file(), 'Missing desktop shortcut'
        print(f'[2/4] Manifest, install-info, and shortcut OK ({info["launchTarget"]})')

        bundled_py = install_dir / 'python' / 'python.exe'
        smoke = subprocess.run(
            [str(bundled_py), '-E', '-s', '-X', 'utf8', str(install_dir / 'run_demo.py'), '--installed', '--smoke'],
            cwd=str(install_dir), env=zero_env, capture_output=True, text=True, timeout=45,
        )
        if smoke.returncode != 0 or 'SMOKE_OK' not in smoke.stdout:
            raise SystemExit(f'Installed smoke failed:\n{smoke.stdout}\n{smoke.stderr}')
        print(f'[3/4] Installed smoke OK ({smoke.stdout.strip()})')

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', 0))
            port = int(sock.getsockname()[1])
        srv_env = {**zero_env, 'AGENT_BENCH_PORT': str(port), 'AGENT_BENCH_NO_BROWSER': '1'}
        proc = subprocess.Popen(
            [str(bundled_py), '-E', '-s', '-X', 'utf8', str(install_dir / 'run_demo.py'), '--installed', '--browser'],
            cwd=str(install_dir), env=srv_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            for _ in range(120):
                try:
                    with opener.open(f'http://127.0.0.1:{port}/api/ready', timeout=1) as resp:
                        if resp.status == 200:
                            break
                except Exception:
                    time.sleep(0.1)
            else:
                raise SystemExit('Installed server failed to become ready')

            with opener.open(f'http://127.0.0.1:{port}/', timeout=5) as resp:
                html = resp.read().decode('utf-8')
                assert resp.status == 200 and 'Agent Bench' in html
                assert 'AGENTHUB' not in html and 'Superagent' not in html

            with opener.open(f'http://127.0.0.1:{port}/api/bootstrap', timeout=5) as resp:
                boot = json.loads(resp.read().decode('utf-8'))
            assert boot['installed'] is True
            assert boot['useLiveHost'] is True
            assert boot['season'] == 'winter'
            assert boot['weather'] == 'snowy'
            assert boot['snowChristmas'] is True
            assert boot['autoWeather'] is False
            assert boot['monitor']['view'] is None
            assert boot['agentMonitor']['rows'] == []
            assert boot['fingerprint']['probeRuns'] == []
            assert 'hub' not in boot
            assert boot['instruments']['styles']

            for removed in ('/api/hub/catalog', '/api/collaboration'):
                try:
                    opener.open(f'http://127.0.0.1:{port}{removed}', timeout=3)
                    raise SystemExit(f'{removed} should return 404')
                except urllib.error.HTTPError as exc:
                    assert exc.code == 404, (removed, exc.code)

            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/fingerprint/desktop/harvest',
                data=b'{}',
                headers={'Content-Type': 'application/json', 'X-Bench-Fingerprint': '1'},
                method='POST',
            )
            with opener.open(req, timeout=5) as resp:
                harvest = json.loads(resp.read().decode('utf-8'))
                assert resp.status == 200
                assert harvest.get('added', 0) == 0
                assert harvest.get('run') is None
            print('[4/4] Clean --installed HTTP/API contract OK')
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()


def main() -> None:
    parser = argparse.ArgumentParser(description='Clean-user zero-Python E2E check for AgentBench-Setup.exe')
    parser.add_argument('installer', type=Path, help='Path to AgentBench-Setup-*-win-x64.exe')
    args = parser.parse_args()
    verify_installer(args.installer)


if __name__ == '__main__':
    main()
