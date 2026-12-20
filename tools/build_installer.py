"""Build the Windows installer and portable zip for Agent Bench.

Outputs into dist/ (ignored by Git):
  AgentBench-Setup-<version>-win-x64.exe   double-click installer + shortcut
  AgentBench-<version>-win-x64.zip         portable payload
  SHA256SUMS.txt                           checksums for both files
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.tags import sys_tags
from packaging.utils import InvalidWheelFilename, parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from version import APP_NAME, APP_VERSION, RELEASE_REPO, PYTHON_VERSION  # noqa: E402

HOST_FILES = (
    'BenchWebViewHost.exe',
    'Microsoft.Web.WebView2.Core.dll',
    'Microsoft.Web.WebView2.WinForms.dll',
    'WebView2Loader.dll',
)
HOST_SOURCE_FILES = ('BenchWebViewHost.cs', 'build.ps1')
SKIP_APP_DIRS = {'__pycache__', '.pytest_cache', 'agent-logos'}

# Payloads are deliberately allow-listed rather than copied from a working
# directory scan. A developer checkout can contain ignored runtime state,
# locally captured demo data, logs or databases under app/data or web/; none
# of those files may ever be bundled into a release installer.
ROOT_PYTHON_FILES = (
    'backend_server.py',
    'collab_design.py',
    'control_design.py',
    'evaluate_six_offline.py',
    'focus_design.py',
    'installer_support.py',
    'palette.py',
    'provider_presets.py',
    'run_demo.py',
    'superagent_bridge.py',
    'verify_report.py',
    'version.py',
)
ROOT_DOC_FILES = (
    'requirements.txt',
    'README.md',
    'README.en.md',
    'LICENSE',
    'SECURITY.md',
    'CONTRIBUTING.md',
    'start-demo.cmd',
)
APP_SOURCE_FILES = (
    'agent_branding.py',
    'agent_overview.py',
    'bench_core.py',
    'bench_fingerprint_mcp.py',
    'bench_tasks.py',
    'cli_metadata.cjs',
    'degradation_detector.py',
    'desktop_probe.py',
    'dubias_detector.py',
    'geo_weather.py',
    'live_agents.py',
    'live_monitor.py',
    'local_proxy.py',
    'model_fingerprint.py',
    'model_identifier.py',
    'observations.py',
    'offline_fixtures.py',
    'presentation.py',
    'probe_runner.py',
    'runtime_monitor.py',
    'six_checks.py',
    'ui_demo_style.py',
    'ui_weather_palette.py',
)
APP_DATA_FILES = (
    'DUBIAS-LICENSE.txt',
    'KBF-LICENSE.txt',
    'KBF-NOTICE.md',
    'PAMELA-LICENSE.txt',
    'THIRD_PARTY_NOTICES.md',
    'dubias_demo_samples.json',
    'dubias_retest_samples.json',
    'kbf-brief.json',
    'pamela-openrouter-8cell-v1.json',
    'shared_detector.bin',
    'tokenizer_bank.json',
)
WEB_FILES = (
    'app.js',
    'clouds.js',
    'collaboration.css',
    'collaboration.js',
    'controls.css',
    'fingerprint.css',
    'fingerprint.js',
    'focus.css',
    'gauges.js',
    'index.html',
    'stone.css',
    'styles.css',
    'ui-select.js',
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _csc_path() -> Path:
    windir = Path(os.environ.get('WINDIR', r'C:\Windows'))
    csc = windir / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        raise SystemExit(f'Requires .NET Framework 4.8 64-bit compiler: {csc}')
    return csc


def create_icon(path: Path) -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:  # pragma: no cover - Pillow is in requirements.txt
        raise SystemExit('Pillow is required to generate the installer icon.') from exc
    image = Image.new('RGBA', (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((10, 10, 246, 246), radius=58, fill=(31, 58, 46, 255))
    draw.rounded_rectangle((24, 24, 232, 232), radius=46, outline=(151, 191, 160, 110), width=5)
    draw.ellipse((58, 58, 198, 198), outline=(190, 219, 195, 65), width=6)
    points = [(48, 140), (86, 140), (108, 84), (136, 178), (160, 110), (180, 140), (208, 140)]
    draw.line(points, fill=(236, 246, 237, 255), width=16, joint='curve')
    for x, y in ((108, 84), (136, 178), (160, 110)):
        draw.ellipse((x - 10, y - 10, x + 10, y + 10), fill=(236, 246, 237, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format='ICO', sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])


def _include_app_file(path: Path) -> bool:
    if any(part in SKIP_APP_DIRS for part in path.parts):
        return False
    if path.name.endswith(('.pyc', '.pyo', '.log', '.lnk')):
        return False
    return True


def collect_payload_files(include_host: bool) -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []

    def add(path: Path, arcname: str) -> None:
        if path.is_file():
            files.append((path, arcname))

    for name in ROOT_PYTHON_FILES:
        add(ROOT / name, name)
    for name in ROOT_DOC_FILES:
        add(ROOT / name, name)

    for name in APP_SOURCE_FILES:
        add(ROOT / 'app' / name, f'app/{name}')
    for name in APP_DATA_FILES:
        add(ROOT / 'app' / 'data' / name, f'app/data/{name}')
    for name in WEB_FILES:
        add(ROOT / 'web' / name, f'web/{name}')

    host_dir = ROOT / 'host'
    for name in HOST_SOURCE_FILES:
        add(host_dir / name, f'host/{name}')
    if include_host:
        for name in HOST_FILES:
            add(host_dir / name, f'host/{name}')
    return files


def host_is_complete() -> bool:
    host_dir = ROOT / 'host'
    return all((host_dir / name).is_file() for name in HOST_FILES)


def build_host() -> None:
    script = ROOT / 'host' / 'build.ps1'
    if not script.is_file():
        raise SystemExit(f'Missing host build script: {script}')
    print('Building WebView2 host via host/build.ps1 ...', flush=True)
    result = subprocess.run(
        ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)],
        cwd=str(ROOT),
    )
    if result.returncode != 0:
        raise SystemExit('WebView2 host build failed.')


def _require_target_builder() -> None:
    if sys.version_info[:2] != PYTHON_VERSION or struct.calcsize('P') != 8:
        major, minor = PYTHON_VERSION
        raise SystemExit(f'Building the installer requires 64-bit Python {major}.{minor}.')


def wheelhouse_filename_problems(wheelhouse: Path) -> list[str]:
    wheels = sorted(wheelhouse.glob('*.whl'))
    if not wheels:
        return ['no wheels']
    supported_tags = set(sys_tags())
    problems: list[str] = []
    saw_native = False
    for wheel in wheels:
        try:
            _, _, _, tags = parse_wheel_filename(wheel.name)
        except InvalidWheelFilename as exc:
            problems.append(f'{wheel.name}: invalid wheel filename ({exc})')
            continue
        if not (tags & supported_tags):
            rendered = ', '.join(str(tag) for tag in sorted(tags, key=str))
            problems.append(
                f'{wheel.name}: no tag compatible with this Python 3.14 x64 runtime ({rendered})')
            continue
        if any(tag.platform != 'any' for tag in tags):
            saw_native = True
    if not saw_native:
        problems.append('no compatible native win_amd64 wheel')
    return problems


def pip_resolution_problems(wheelhouse: Path) -> list[str]:
    """Resolve requirements against the wheelhouse with the real 3.14 x64 pip."""
    try:
        result = subprocess.run(
            [sys.executable, '-m', 'pip', '--isolated', '--disable-pip-version-check',
             '--no-input', 'install', '--dry-run', '--ignore-installed', '--no-index',
             '--find-links', str(wheelhouse), '--only-binary=:all:', '--no-cache-dir',
             '-r', str(ROOT / 'requirements.txt')],
            cwd=str(ROOT), capture_output=True, text=True, timeout=120,
        )
    except Exception as exc:
        return [f'pip offline resolution failed: {exc}']
    if result.returncode == 0:
        return []
    detail = (result.stderr + '\n' + result.stdout).strip()
    if len(detail) > 1500:
        detail = detail[-1500:]
    return [f'pip offline resolution failed: {detail}']


def wheelhouse_problems(wheelhouse: Path) -> list[str]:
    if sys.version_info[:2] != PYTHON_VERSION or struct.calcsize('P') != 8 or sys.platform != 'win32':
        major, minor = PYTHON_VERSION
        return [f'wheelhouse validation requires 64-bit Python {major}.{minor} on Windows']
    problems = wheelhouse_filename_problems(wheelhouse)
    if problems:
        return problems
    return pip_resolution_problems(wheelhouse)


def _previous_wheelhouse_path(target: Path) -> Path:
    base = target.with_name(target.name + '-previous-' +
                            datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S'))
    candidate = base
    index = 2
    while candidate.exists():
        candidate = Path(f'{base}-{index}')
        index += 1
    return candidate


def ensure_wheelhouse(refresh: bool = False) -> Path:
    target = ROOT / 'build' / 'wheelhouse'
    if not refresh:
        if target.is_dir():
            problems = wheelhouse_problems(target)
            if not problems:
                return target
            raise SystemExit(
                'Existing runtime wheelhouse failed validation and was left untouched: ' +
                '; '.join(problems) + '\nRun with --refresh-wheels to download a replacement.')
        if target.exists():
            raise SystemExit(f'Wheelhouse path exists but is not a directory: {target}')

    if target.exists() and not target.is_dir():
        raise SystemExit(f'Wheelhouse path exists but is not a directory: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='wheelhouse-download-', dir=str(target.parent)))
    backup: Path | None = None
    try:
        print('Downloading runtime wheels for 64-bit Python 3.14 ...', flush=True)
        result = subprocess.run(
            [sys.executable, '-m', 'pip', 'download', '--only-binary=:all:',
             '--platform', 'win_amd64', '--implementation', 'cp',
             '--python-version', '3.14', '--abi', 'cp314',
             '--disable-pip-version-check', '-r', str(ROOT / 'requirements.txt'),
             '-d', str(staging)],
            cwd=str(ROOT),
        )
        if result.returncode != 0:
            raise SystemExit('Could not download wheels; existing wheelhouse was left untouched.')
        problems = wheelhouse_problems(staging)
        if problems:
            raise SystemExit(
                'Downloaded wheelhouse is incompatible with Python 3.14 x64; '
                'existing wheelhouse was left untouched: ' + '; '.join(problems))
        if target.exists():
            backup = _previous_wheelhouse_path(target)
            try:
                os.rename(target, backup)
            except OSError as exc:
                raise SystemExit(f'Could not isolate existing wheelhouse before replacement: {exc}')
            try:
                os.rename(staging, target)
            except OSError as exc:
                try:
                    os.rename(backup, target)
                except OSError:
                    pass
                raise SystemExit(
                    'Could not install refreshed wheelhouse; previous cache preserved: ' + str(exc))
            shutil.rmtree(backup, ignore_errors=True)
            backup = None
        else:
            os.rename(staging, target)
        staging = None
        return target
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if backup is not None and backup.exists() and not target.exists():
            try:
                os.rename(backup, target)
            except OSError:
                pass


def stage_payload(staging: Path, version: str, icon: Path,
                  wheelhouse: Path | None = None) -> list[tuple[Path, str]]:
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    files = collect_payload_files(include_host=host_is_complete())
    for source, arcname in files:
        destination = staging / Path(arcname)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    shutil.copy2(icon, staging / 'AgentBench.ico')
    if wheelhouse is not None:
        wheel_dir = staging / 'wheelhouse'
        wheel_dir.mkdir(parents=True, exist_ok=True)
        for wheel in sorted(wheelhouse.glob('*.whl')):
            shutil.copy2(wheel, wheel_dir / wheel.name)
    manifest = {
        'app': APP_NAME,
        'version': version,
        'releaseRepo': RELEASE_REPO,
        'builtAt': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'hasNativeHost': host_is_complete(),
        'offlineWheels': bool(wheelhouse is not None),
    }
    (staging / 'install-manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return files


def zip_staging(staging: Path, zip_path: Path) -> None:
    files = sorted(p for p in staging.rglob('*') if p.is_file())
    with ZipFile(zip_path, 'w', compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files:
            archive.write(path, path.relative_to(staging).as_posix())


def compile_installer(payload_zip: Path, icon: Path, output: Path) -> None:
    csc = _csc_path()
    source = ROOT / 'installer' / 'AgentBenchInstaller.cs'
    if not source.is_file():
        raise SystemExit(f'Missing installer source: {source}')
    cmd = [
        str(csc), '/nologo', '/codepage:65001', '/target:winexe', '/platform:x64', '/optimize+',
        f'/out:{output}',
        f'/win32icon:{icon}',
        '/r:System.Windows.Forms.dll',
        '/r:System.Drawing.dll',
        '/r:System.IO.Compression.dll',
        '/r:System.IO.Compression.FileSystem.dll',
        f'/resource:{payload_zip},AgentBenchPayload.zip',
        str(source),
    ]
    result = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stdout + '\n' + result.stderr).strip()
        raise SystemExit(f'Installer compilation failed:\n{detail}')


def build(version: str, output_dir: Path, skip_host: bool = False,
          with_wheels: bool = False, refresh_wheels: bool = False,
          wheelhouse_dir: Path | None = None) -> dict[str, object]:
    if sys.platform != 'win32':
        raise SystemExit('The Windows installer can only be built on Windows.')
    _require_target_builder()
    if not skip_host and not host_is_complete():
        build_host()
    include_host = host_is_complete()
    if not include_host:
        print('Warning: native WebView2 host is not built; installer will fall back to the browser.',
              flush=True)

    output_dir.mkdir(parents=True, exist_ok=True)
    if with_wheels:
        if wheelhouse_dir is not None:
            wheelhouse = Path(wheelhouse_dir).resolve()
            if not wheelhouse.is_dir():
                raise SystemExit(f'Wheelhouse directory not found: {wheelhouse}')
            problems = wheelhouse_problems(wheelhouse)
            if problems:
                raise SystemExit('Runtime wheelhouse is incompatible with Python 3.14 x64: ' +
                                 '; '.join(problems))
        else:
            wheelhouse = ensure_wheelhouse(refresh_wheels)
    else:
        wheelhouse = None
    icon = ROOT / 'build' / 'installer-icon' / 'AgentBench.ico'
    create_icon(icon)

    setup_name = f'AgentBench-Setup-{version}-win-x64.exe'
    portable_name = f'AgentBench-{version}-win-x64.zip'
    setup_path = output_dir / setup_name
    portable_path = output_dir / portable_name

    staging = Path(tempfile.mkdtemp(prefix='agent-bench-stage-', dir=str(ROOT / 'build')))
    try:
        stage_payload(staging, version, icon, wheelhouse)
        zip_staging(staging, portable_path)
        payload_zip = staging.parent / 'agent-bench-payload.zip'
        try:
            shutil.copy2(portable_path, payload_zip)
            compile_installer(payload_zip, icon, setup_path)
        finally:
            try:
                payload_zip.unlink()
            except OSError:
                pass
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    checksums = (
        f'{_sha256(setup_path)}  {setup_name}\n'
        f'{_sha256(portable_path)}  {portable_name}\n'
    )
    (output_dir / 'SHA256SUMS.txt').write_text(checksums, encoding='utf-8')
    result = {
        'version': version,
        'installer': str(setup_path),
        'portable': str(portable_path),
        'checksums': str(output_dir / 'SHA256SUMS.txt'),
        'installerBytes': setup_path.stat().st_size,
        'portableBytes': portable_path.stat().st_size,
        'hasHost': include_host,
        'offlineWheels': wheelhouse is not None,
    }
    print(f"Installer: {setup_path} ({result['installerBytes']:,} bytes)", flush=True)
    print(f"Portable:  {portable_path} ({result['portableBytes']:,} bytes)", flush=True)
    print(f"Checksums: {result['checksums']}", flush=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description='Build Agent Bench Windows installer')
    parser.add_argument('--version', default=APP_VERSION)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'dist')
    parser.add_argument('--skip-host', action='store_true',
                        help='Do not run host/build.ps1; package existing host files if complete')
    parser.add_argument('--with-wheels', action='store_true',
                        help='Bundle Python wheels so installation can run offline')
    parser.add_argument('--refresh-wheels', action='store_true',
                        help='Re-download the wheelhouse before bundling')
    parser.add_argument('--wheelhouse-dir', type=Path,
                        help='Use an existing wheelhouse directory with --with-wheels')
    args = parser.parse_args()
    if args.wheelhouse_dir and not args.with_wheels:
        parser.error('--wheelhouse-dir requires --with-wheels')
    build(args.version, args.output_dir.resolve(), skip_host=args.skip_host,
          with_wheels=args.with_wheels, refresh_wheels=args.refresh_wheels,
          wheelhouse_dir=args.wheelhouse_dir)


if __name__ == '__main__':
    main()
