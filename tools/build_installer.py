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
import urllib.request
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.tags import sys_tags
from packaging.utils import InvalidWheelFilename, parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_release import files as release_files  # noqa: E402
from version import (  # noqa: E402
    APP_NAME, APP_VERSION, EMBEDDED_PYTHON_SHA256, EMBEDDED_PYTHON_VERSION,
    PYTHON_VERSION, RELEASE_REPO,
)

EMBEDDED_PYTHON_URLS = (
    f'https://cdn.npmmirror.com/binaries/python/{EMBEDDED_PYTHON_VERSION}/python-{EMBEDDED_PYTHON_VERSION}-embed-amd64.zip',
    f'https://mirrors.huaweicloud.com/python/{EMBEDDED_PYTHON_VERSION}/python-{EMBEDDED_PYTHON_VERSION}-embed-amd64.zip',
    f'https://www.python.org/ftp/python/{EMBEDDED_PYTHON_VERSION}/python-{EMBEDDED_PYTHON_VERSION}-embed-amd64.zip',
)

HOST_FILES = (
    'BenchWebViewHost.exe',
    'Microsoft.Web.WebView2.Core.dll',
    'Microsoft.Web.WebView2.WinForms.dll',
    'WebView2Loader.dll',
)
HOST_SOURCE_FILES = ('BenchWebViewHost.cs', 'build.ps1')
# Keep the original installer allow-list policy, but use the tagged release
# inventory so new runtime modules, fonts, weather assets and icons stay in sync.
INSTALLER_EXTRAS = (
    'README.en.md', 'SNOWY_DEMO.md', 'LICENSE', 'SECURITY.md', 'CONTRIBUTING.md',
    'design-tokens.json', 'app/data/DUBIAS-LICENSE.txt', 'app/data/PAMELA-LICENSE.txt',
    'app/bench_fingerprint_mcp.py', 'app/local_proxy.py', 'app/offline_fixtures.py',
    *(f'host/{name}' for name in HOST_SOURCE_FILES),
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
    for source in (ROOT / 'installer' / 'AgentBench.ico', ROOT / 'app' / 'agent-bench.ico'):
        if source.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.resolve() != source.resolve():
                shutil.copy2(source, path)
            return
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


def collect_payload_files(include_host: bool) -> list[tuple[Path, str]]:
    names = list(release_files('runtime', root=ROOT, include_host=include_host))
    seen = {name.casefold() for name in names}
    for name in INSTALLER_EXTRAS:
        path = ROOT / name
        if name.casefold() in seen or not path.exists():
            continue
        if not path.is_file() or path.resolve(strict=True) != path:
            raise ValueError('Invalid installer asset: ' + name)
        names.append(name)
        seen.add(name.casefold())
    return [(ROOT / name, name) for name in names]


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


def ensure_embedded_python_zip(refresh: bool = False,
                               explicit_zip: Path | None = None) -> Path:
    if explicit_zip is not None:
        candidate = Path(explicit_zip).resolve()
        if not candidate.is_file():
            raise SystemExit(f'Embedded Python archive not found: {candidate}')
        digest = _sha256(candidate)
        if digest != EMBEDDED_PYTHON_SHA256:
            raise SystemExit(
                f'Embedded Python SHA-256 mismatch for {candidate}: got {digest}, '
                f'expected {EMBEDDED_PYTHON_SHA256}')
        return candidate

    cache_dir = ROOT / 'build' / 'cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f'python-{EMBEDDED_PYTHON_VERSION}-embed-amd64.zip'
    if not refresh and target.is_file():
        if _sha256(target) == EMBEDDED_PYTHON_SHA256:
            return target
        target.unlink()

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    errors: list[str] = []
    for url in EMBEDDED_PYTHON_URLS:
        print(f'Downloading embedded Python {EMBEDDED_PYTHON_VERSION} (direct): {url}', flush=True)
        tmp_fd, tmp_name = tempfile.mkstemp(prefix='py-embed-', suffix='.zip', dir=str(cache_dir))
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'AgentBenchBuilder/1.0'})
            with opener.open(req, timeout=120) as resp, tmp_path.open('wb') as out:
                shutil.copyfileobj(resp, out)
            digest = _sha256(tmp_path)
            if digest != EMBEDDED_PYTHON_SHA256:
                raise ValueError(f'SHA-256 mismatch: {digest}')
            os.replace(tmp_path, target)
            return target
        except Exception as exc:
            errors.append(f'{url}: {exc}')
            try:
                tmp_path.unlink()
            except OSError:
                pass
    raise SystemExit('Could not download verified embedded Python archive:\n' + '\n'.join(errors))


def stage_embedded_python(staging: Path, embedded_zip: Path, wheelhouse: Path) -> None:
    python_dir = staging / 'python'
    if python_dir.exists():
        shutil.rmtree(python_dir)
    python_dir.mkdir(parents=True, exist_ok=True)
    with ZipFile(embedded_zip) as archive:
        archive.extractall(python_dir)

    site_packages = python_dir / 'Lib' / 'site-packages'
    site_packages.mkdir(parents=True, exist_ok=True)
    print('Installing runtime wheels into embedded Python site-packages ...', flush=True)
    result = subprocess.run(
        [sys.executable, '-m', 'pip', '--isolated', '--disable-pip-version-check',
         '--no-input', 'install', '--no-index', '--find-links', str(wheelhouse),
         '--only-binary=:all:', '--no-cache-dir', '--no-compile',
         '--target', str(site_packages), '-r', str(ROOT / 'requirements.txt')],
        cwd=str(ROOT), capture_output=True, text=True, timeout=300,
    )
    if result.returncode != 0:
        detail = (result.stderr + '\n' + result.stdout).strip()
        raise SystemExit(f'Failed to populate embedded Python site-packages:\n{detail}')

    # Ensure pywin32 runtime DLLs are loadable directly alongside python.exe/pythonw.exe.
    pywin32_sys = site_packages / 'pywin32_system32'
    if pywin32_sys.is_dir():
        for dll in sorted(pywin32_sys.glob('*.dll')):
            shutil.copy2(dll, python_dir / dll.name)

    major, minor = PYTHON_VERSION
    pth_file = python_dir / f'python{major}{minor}._pth'
    pth_lines = [
        f'python{major}{minor}.zip',
        '.',
        '..',
        'Lib/site-packages',
        'Lib/site-packages/win32',
        'Lib/site-packages/win32/lib',
        'Lib/site-packages/Pythonwin',
        'import site',
    ]
    pth_file.write_text('\n'.join(pth_lines) + '\n', encoding='utf-8')

    # Strip any stray bytecode caches to keep payload compact and deterministic.
    for cache_dir in list(python_dir.rglob('__pycache__')):
        shutil.rmtree(cache_dir, ignore_errors=True)

    # Verify the staged embedded runtime in a clean minimal environment.
    embedded_exe = python_dir / 'python.exe'
    with tempfile.TemporaryDirectory(prefix='agent-bench-embed-probe-') as probe_home:
        clean_env = {
            k: os.environ[k]
            for k in ('SystemRoot', 'WINDIR', 'SystemDrive', 'TEMP', 'TMP', 'ComSpec')
            if k in os.environ
        }
        clean_env['PATH'] = os.path.join(clean_env.get('SystemRoot', r'C:\Windows'), 'System32')
        clean_env['USERPROFILE'] = probe_home
        clean_env['AGENT_BENCH_HOME'] = os.path.join(probe_home, 'bench-home')
        probe = (
            'import sys, struct, fastapi, uvicorn, websockets, PIL, psutil, win32cred, pywintypes; '
            'assert sys.version_info[:2] == (3, 14) and struct.calcsize("P") == 8; '
            'from backend_server import BenchBackendState; '
            's = BenchBackendState(use_live_host=False, initial_season="winter", initial_weather="snowy", '
            'auto_weather=False, allow_geo_sync=False, installed=True); '
            'b = s.build_bootstrap(); s.stop(); '
            'assert b["installed"] is True and b["instruments"]["styles"]; '
            'print("EMBEDDED_PYTHON_OK", sys.executable)'
        )
        check = subprocess.run(
            [str(embedded_exe), '-E', '-s', '-X', 'utf8', '-c', probe],
            cwd=str(staging), env=clean_env, capture_output=True, text=True, timeout=60,
        )
    if check.returncode != 0:
        detail = (check.stderr + '\n' + check.stdout).strip()
        raise SystemExit(f'Embedded Python runtime verification failed:\n{detail}')
    print(check.stdout.strip(), flush=True)


def stage_payload(staging: Path, version: str, icon: Path,
                  wheelhouse: Path | None = None,
                  embedded_python_zip: Path | None = None) -> list[tuple[Path, str]]:
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    files = collect_payload_files(include_host=host_is_complete())
    for source, arcname in files:
        destination = staging / Path(arcname)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    shutil.copy2(icon, staging / 'AgentBench.ico')
    if embedded_python_zip is not None:
        if wheelhouse is None:
            raise SystemExit('Embedded Python staging requires a validated wheelhouse.')
        stage_embedded_python(staging, embedded_python_zip, wheelhouse)
    elif wheelhouse is not None:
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
        'offlineWheels': bool(wheelhouse is not None and embedded_python_zip is None),
        'embeddedPython': bool(embedded_python_zip is not None),
        'embeddedPythonVersion': EMBEDDED_PYTHON_VERSION if embedded_python_zip is not None else None,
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
          wheelhouse_dir: Path | None = None,
          with_embedded_python: bool = False,
          refresh_embedded_python: bool = False,
          embedded_python_zip: Path | None = None) -> dict[str, object]:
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
    need_wheels = with_wheels or with_embedded_python
    if need_wheels:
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

    resolved_embedded_zip: Path | None = None
    if with_embedded_python:
        resolved_embedded_zip = ensure_embedded_python_zip(
            refresh=refresh_embedded_python, explicit_zip=embedded_python_zip)

    icon = ROOT / 'build' / 'installer-icon' / 'AgentBench.ico'
    create_icon(icon)

    setup_name = f'AgentBench-Setup-{version}-win-x64.exe'
    portable_name = f'AgentBench-{version}-win-x64.zip'
    setup_path = output_dir / setup_name
    portable_path = output_dir / portable_name

    staging = Path(tempfile.mkdtemp(prefix='agent-bench-stage-', dir=str(ROOT / 'build')))
    try:
        stage_payload(staging, version, icon, wheelhouse, resolved_embedded_zip)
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
        'offlineWheels': wheelhouse is not None and resolved_embedded_zip is None,
        'embeddedPython': resolved_embedded_zip is not None,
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
                        help='Use an existing wheelhouse directory with --with-wheels or --with-embedded-python')
    parser.add_argument('--with-embedded-python', action='store_true',
                        help='Bundle official embedded Python 3.14 x64 runtime with pre-installed dependencies')
    parser.add_argument('--refresh-embedded-python', action='store_true',
                        help='Re-download the official embedded Python archive')
    parser.add_argument('--embedded-python-zip', type=Path,
                        help='Use an existing verified embedded Python 3.14 x64 zip archive')
    args = parser.parse_args()
    if args.wheelhouse_dir and not (args.with_wheels or args.with_embedded_python):
        parser.error('--wheelhouse-dir requires --with-wheels or --with-embedded-python')
    if args.embedded_python_zip and not args.with_embedded_python:
        parser.error('--embedded-python-zip requires --with-embedded-python')
    build(args.version, args.output_dir.resolve(), skip_host=args.skip_host,
          with_wheels=args.with_wheels, refresh_wheels=args.refresh_wheels,
          wheelhouse_dir=args.wheelhouse_dir,
          with_embedded_python=args.with_embedded_python,
          refresh_embedded_python=args.refresh_embedded_python,
          embedded_python_zip=args.embedded_python_zip)


if __name__ == '__main__':
    main()
