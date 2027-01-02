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
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
from zipfile import ZIP_DEFLATED, ZipFile

try:
    from packaging.tags import sys_tags
    from packaging.utils import InvalidWheelFilename, parse_wheel_filename
except ModuleNotFoundError:
    from pip._vendor.packaging.tags import sys_tags
    from pip._vendor.packaging.utils import InvalidWheelFilename, parse_wheel_filename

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


def _git_source_info(root: Path) -> dict[str, object]:
    """Collect non-sensitive Git commit & clean-state metadata (no host paths)."""
    if not (root / '.git').exists():
        return {'gitCommit': None, 'gitShortCommit': None, 'gitDirty': None}
    try:
        commit = subprocess.check_output(
            ['git', '--no-optional-locks', 'rev-parse', 'HEAD'],
            cwd=str(root), text=True, stderr=subprocess.DEVNULL, timeout=10,
        ).strip()
        short_sha = subprocess.check_output(
            ['git', '--no-optional-locks', 'rev-parse', '--short', 'HEAD'],
            cwd=str(root), text=True, stderr=subprocess.DEVNULL, timeout=10,
        ).strip()
        porcelain = subprocess.check_output(
            ['git', '--no-optional-locks', 'status', '--porcelain'],
            cwd=str(root), text=True, stderr=subprocess.DEVNULL, timeout=10,
        ).strip()
        return {
            'gitCommit': commit or None,
            'gitShortCommit': short_sha or None,
            'gitDirty': bool(porcelain),
        }
    except Exception:
        return {'gitCommit': None, 'gitShortCommit': None, 'gitDirty': None}


def _node_version_text() -> str | None:
    node = shutil.which('node')
    if not node:
        return None
    try:
        out = subprocess.check_output([node, '--version'], text=True, stderr=subprocess.DEVNULL, timeout=10)
        return out.strip() or None
    except Exception:
        return None


def _collect_reference_digests(root: Path) -> tuple[str | None, dict[str, str]]:
    banks_path = root / 'tools' / 'banks.json'
    if not banks_path.is_file():
        return None, {}
    banks_sha = _sha256(banks_path)
    try:
        banks = json.loads(banks_path.read_text(encoding='utf-8'))
    except Exception:
        return banks_sha, {}
    digests: dict[str, str] = {}
    if isinstance(banks, dict):
        for name in sorted(banks):
            rel = f'app/data/{name}'
            item = root / rel
            if item.is_file():
                digests[rel] = _sha256(item)
    return banks_sha, digests


def build_provenance_manifest(
    *,
    root: Path,
    version: str,
    built_at: str,
    include_host: bool,
    embedded_python: bool,
    setup_path: Path,
    portable_path: Path,
    archive_entry_count: int,
) -> dict[str, object]:
    """Build a non-sensitive provenance record using strictly repo-relative paths."""
    runtime_entries = list(release_files('runtime', root=root, include_host=include_host))
    host_generated = [
        name for name in runtime_entries
        if name.startswith('host/') and name.lower().endswith(('.exe', '.dll'))
    ]
    runtime_inventory = [
        {
            'path': name,
            'sha256': _sha256(root / name),
            'bytes': (root / name).stat().st_size,
        }
        for name in sorted(runtime_entries)
    ]
    banks_sha, ref_banks = _collect_reference_digests(root)
    req_path = root / 'requirements.txt'
    cons_path = root / 'constraints.txt'
    rf_path = root / 'release-files.txt'

    return {
        'schemaVersion': 1,
        'app': APP_NAME,
        'version': version,
        'releaseRepo': RELEASE_REPO,
        'builtAt': built_at,
        'source': _git_source_info(root),
        'toolchain': {
            'platform': 'win-x64',
            'pythonVersion': platform.python_version(),
            'pythonArch': '64bit' if struct.calcsize('P') == 8 else '32bit',
            'nodeVersion': _node_version_text(),
            'hasNativeHost': bool(include_host),
            'embeddedPython': bool(embedded_python),
            'embeddedPythonVersion': EMBEDDED_PYTHON_VERSION if embedded_python else None,
            'embeddedPythonSha256': EMBEDDED_PYTHON_SHA256 if embedded_python else None,
        },
        'digests': {
            'requirementsTxtSha256': _sha256(req_path) if req_path.is_file() else None,
            'constraintsTxtSha256': _sha256(cons_path) if cons_path.is_file() else None,
            'releaseFilesTxtSha256': _sha256(rf_path) if rf_path.is_file() else None,
            'banksJsonSha256': banks_sha,
            'referenceBanks': ref_banks,
        },
        'inventory': {
            'runtimeExpectedCount': len(runtime_entries),
            'hostGeneratedFiles': sorted(host_generated),
            'archiveEntryCount': int(archive_entry_count),
            'runtimeFiles': runtime_inventory,
        },
        'artifacts': {
            'installer': {
                'filename': setup_path.name,
                'bytes': setup_path.stat().st_size,
                'sha256': _sha256(setup_path),
            },
            'portable': {
                'filename': portable_path.name,
                'bytes': portable_path.stat().st_size,
                'sha256': _sha256(portable_path),
            },
        },
    }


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


def collect_payload_files(include_host: bool, *, require_extras: bool = False) -> list[tuple[Path, str]]:
    names = list(release_files('runtime', root=ROOT, include_host=include_host))
    seen = {name.casefold() for name in names}
    for name in INSTALLER_EXTRAS:
        if name.casefold() in seen:
            continue
        path = ROOT / name
        if not path.exists():
            if require_extras:
                raise FileNotFoundError('Missing required installer asset: ' + name)
            continue
        if not path.is_file() or path.resolve(strict=True) != path:
            raise ValueError('Invalid installer asset: ' + name)
        names.append(name)
        seen.add(name.casefold())
    return [(ROOT / name, name) for name in names]


def host_is_complete() -> bool:
    host_dir = ROOT / 'host'
    return all((host_dir / name).is_file() for name in HOST_FILES)


def host_is_stale() -> bool:
    exe = ROOT / 'host' / 'BenchWebViewHost.exe'
    if not exe.is_file():
        return True
    exe_mtime = exe.stat().st_mtime
    inputs = (
        ROOT / 'host' / 'BenchWebViewHost.cs',
        ROOT / 'host' / 'build.ps1',
        ROOT / 'app' / 'agent-bench.ico',
    )
    return any(p.is_file() and p.stat().st_mtime > exe_mtime for p in inputs)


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

    # Remove pip-generated console launcher EXEs under site-packages/bin (and Scripts) that
    # embed build-host absolute python.exe shebangs (P1-02); AgentBench invokes python.exe directly.
    import csv
    import io
    pruned_norm_paths: set[str] = set()
    pruned_dirs: list[Path] = [
        (site_packages / 'bin').resolve(),
        (site_packages / 'Scripts').resolve(),
        (python_dir / 'bin').resolve(),
        (python_dir / 'Scripts').resolve(),
    ]
    for launcher_dir in (site_packages / 'bin', site_packages / 'Scripts', python_dir / 'bin', python_dir / 'Scripts'):
        if launcher_dir.is_dir():
            for item in launcher_dir.rglob('*'):
                if item.is_file():
                    pruned_norm_paths.add(os.path.normcase(str(item.resolve())))
            shutil.rmtree(launcher_dir, ignore_errors=True)
    for record_file in site_packages.glob('*.dist-info/RECORD'):
        try:
            raw_text = record_file.read_text(encoding='utf-8')
            rows = list(csv.reader(io.StringIO(raw_text)))
            cleaned_rows: list[list[str]] = []
            changed = False
            for row in rows:
                if not row:
                    continue
                rel_entry = row[0].strip()
                resolved_entry = (site_packages / rel_entry).resolve()
                norm_entry = os.path.normcase(str(resolved_entry))
                rel_parts = [p.lower() for p in Path(rel_entry.replace('\\', '/')).parts]
                is_launcher_rel = (
                    ('bin' in rel_parts or 'scripts' in rel_parts)
                    and not resolved_entry.exists()
                )
                is_pruned = (
                    norm_entry in pruned_norm_paths
                    or any(norm_entry.startswith(os.path.normcase(str(pd)) + os.sep) for pd in pruned_dirs)
                    or is_launcher_rel
                )
                if is_pruned:
                    changed = True
                    continue
                cleaned_rows.append(row)
            if changed:
                out_buf = io.StringIO()
                writer = csv.writer(out_buf, lineterminator='\n')
                writer.writerows(cleaned_rows)
                record_file.write_text(out_buf.getvalue(), encoding='utf-8')
        except OSError:
            pass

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
    for pyc_file in list(python_dir.rglob('*.pyc')):
        try:
            pyc_file.unlink()
        except OSError:
            pass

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
            'import pathlib, ssl, sys, struct, fastapi, uvicorn, websockets, PIL, psutil, win32cred, pywintypes, truststore, certifi, numpy; '
            'assert sys.version_info[:2] == (3, 14) and struct.calcsize("P") == 8; '
            'tctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT); '
            'assert pathlib.Path(certifi.where()).is_file(); '
            'from backend_server import BenchBackendState; '
            's = BenchBackendState(use_live_host=False, initial_season="winter", initial_weather="snowy", '
            'auto_weather=False, allow_geo_sync=False, installed=True); '
            'b = s.build_bootstrap(); s.stop(); '
            'assert b["installed"] is True and b["instruments"]["styles"]; '
            'print("EMBEDDED_PYTHON_OK", sys.executable)'
        )
        check = subprocess.run(
            [str(embedded_exe), '-B', '-E', '-s', '-X', 'utf8', '-c', probe],
            cwd=str(staging), env=clean_env, capture_output=True, text=True, timeout=60,
        )
    if check.returncode != 0:
        detail = (check.stderr + '\n' + check.stdout).strip()
        raise SystemExit(f'Embedded Python runtime verification failed:\n{detail}')
    print(check.stdout.strip(), flush=True)


def stage_payload(staging: Path, version: str, icon: Path,
                  wheelhouse: Path | None = None,
                  embedded_python_zip: Path | None = None,
                  built_at: str | None = None) -> list[tuple[Path, str]]:
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    include_host = host_is_complete()
    files = collect_payload_files(include_host=include_host, require_extras=True)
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
    src_info = _git_source_info(ROOT)
    runtime_entries = list(release_files('runtime', root=ROOT, include_host=include_host))
    manifest = {
        'app': APP_NAME,
        'version': version,
        'releaseRepo': RELEASE_REPO,
        'builtAt': built_at or datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'gitCommit': src_info['gitCommit'],
        'gitDirty': src_info['gitDirty'],
        'runtimeExpectedCount': len(runtime_entries),
        'hasNativeHost': include_host,
        'offlineWheels': bool(wheelhouse is not None and embedded_python_zip is None),
        'embeddedPython': bool(embedded_python_zip is not None),
        'embeddedPythonVersion': EMBEDDED_PYTHON_VERSION if embedded_python_zip is not None else None,
    }
    (staging / 'install-manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
        newline='\n',
    )
    return files


def zip_staging(staging: Path, zip_path: Path) -> None:
    for cache_dir in list(staging.rglob('__pycache__')):
        shutil.rmtree(cache_dir, ignore_errors=True)
    for pyc_file in list(staging.rglob('*.pyc')):
        try:
            pyc_file.unlink()
        except OSError:
            pass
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
    ]
    logo_png = ROOT / 'web' / 'agent-bench-icon.png'
    if logo_png.is_file():
        cmd.append(f'/resource:{logo_png},AgentBenchLogo.png')
    taskbar_ico = ROOT / 'app' / 'agent-bench.ico'
    if taskbar_ico.is_file():
        cmd.append(f'/resource:{taskbar_ico},AgentBenchTaskbar.ico')
    cmd.append(str(source))
    result = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stdout + '\n' + result.stderr).strip()
        raise SystemExit(f'Installer compilation failed:\n{detail}')


def verify_release_artifacts(
    setup_path: Path,
    portable_path: Path,
    checksums_path: Path,
    *,
    expected_version: str,
    require_embedded_python: bool = False,
    provenance_path: Path | None = None,
    verify_full_inventory: bool = False,
    source_root: Path | None = None,
    verify_embedded_payload: bool = False,
) -> dict[str, object]:
    """Post-build integrity gate verifying manifest, dynamic release-files inventory,
    embedded payload equality, provenance, and embedded Python portability."""
    errors: list[str] = []
    if not setup_path.is_file():
        errors.append(f'Missing installer executable: {setup_path}')
    if not portable_path.is_file():
        errors.append(f'Missing portable zip: {portable_path}')
    if not checksums_path.is_file():
        errors.append(f'Missing checksums file: {checksums_path}')
    if provenance_path is not None and not provenance_path.is_file():
        errors.append(f'Missing provenance manifest: {provenance_path}')
    if errors:
        raise SystemExit('Release gate failed:\n' + '\n'.join(errors))

    # Verify SHA256SUMS.txt uses pure LF line endings (no CR/CRLF) and matches actual files
    raw_checksums = checksums_path.read_bytes()
    if b'\r' in raw_checksums:
        errors.append('SHA256SUMS.txt contains CR/CRLF line endings (must be pure LF for sha256sum -c)')
    sum_lines = [ln.strip() for ln in raw_checksums.decode('utf-8').splitlines() if ln.strip()]
    expected_sums = {
        setup_path.name: _sha256(setup_path),
        portable_path.name: _sha256(portable_path),
    }
    if provenance_path is not None:
        expected_sums[provenance_path.name] = _sha256(provenance_path)
    found_sums: dict[str, str] = {}
    for ln in sum_lines:
        parts = ln.split('  ', 1)
        if len(parts) == 2:
            found_sums[parts[1].strip()] = parts[0].strip().lower()
    for fname, digest in expected_sums.items():
        if found_sums.get(fname) != digest:
            errors.append(f'SHA256SUMS mismatch for {fname}')

    if verify_embedded_payload:
        portable_bytes = portable_path.read_bytes()
        setup_bytes = setup_path.read_bytes()
        if portable_bytes not in setup_bytes:
            errors.append('Installer EXE does not embed the exact portable ZIP payload bytes (asset mismatch/replacement)')

    src_root = (source_root or ROOT).resolve()
    runtime_expected_count: int | None = None
    expected_runtime_list: list[str] = []

    with ZipFile(portable_path, 'r') as archive:
        bad_member = archive.testzip()
        if bad_member is not None:
            errors.append(f'Corrupted ZIP member CRC: {bad_member}')
        raw_namelist = archive.namelist()
        names = set(raw_namelist)
        if len(raw_namelist) != len(names):
            errors.append(f'Duplicate entries detected in portable zip ({len(raw_namelist)} != {len(names)})')
        if 'install-manifest.json' not in names:
            errors.append('Missing install-manifest.json in portable zip')
            manifest = {}
        else:
            manifest = json.loads(archive.read('install-manifest.json').decode('utf-8'))

        if manifest.get('version') != expected_version:
            errors.append(f"Manifest version mismatch: {manifest.get('version')} != {expected_version}")

        required_entries = (
            'run_demo.py',
            'backend_server.py',
            'app/agent_registry.py',
            'app/bench_core.py',
            'app/tls_http.py',
            'app/agent_discovery/__init__.py',
            'app/agent_discovery/resolver.py',
            'app/agent_discovery/validation.py',
            'app/agent_discovery/catalog.py',
            'web/index.html',
            'web/app.js',
            'web/discovery.js',
            'requirements.txt',
            'version.py',
        )
        for req in required_entries:
            if req not in names:
                errors.append(f'Missing required payload file: {req}')

        if verify_full_inventory:
            include_host = bool(manifest.get('hasNativeHost'))
            expected_runtime_list = list(release_files('runtime', root=src_root, include_host=include_host))
            runtime_expected_count = len(expected_runtime_list)
            if manifest.get('runtimeExpectedCount') is not None and int(manifest['runtimeExpectedCount']) != runtime_expected_count:
                errors.append(
                    f"Manifest runtimeExpectedCount mismatch: {manifest.get('runtimeExpectedCount')} != {runtime_expected_count}"
                )
            missing_runtime = [item for item in expected_runtime_list if item not in names]
            if missing_runtime:
                errors.append(
                    f'Missing runtime files from release-files.txt ({len(missing_runtime)}): {missing_runtime[:10]}'
                )
            mismatched_runtime: list[str] = []
            for item in expected_runtime_list:
                if item not in names:
                    continue
                arc_sha = hashlib.sha256(archive.read(item)).hexdigest()
                disk_sha = _sha256(src_root / item)
                if arc_sha != disk_sha:
                    mismatched_runtime.append(item)
                    if len(mismatched_runtime) >= 10:
                        break
            if mismatched_runtime:
                errors.append(
                    f'Runtime file byte mismatch vs workspace ({len(mismatched_runtime)}): {mismatched_runtime[:10]}'
                )
            if include_host:
                missing_host = [f'host/{hf}' for hf in HOST_FILES if f'host/{hf}' not in names]
                if missing_host:
                    errors.append(f'Missing host generated files in archive: {missing_host}')

        forbidden_prefixes = ('Microsoft/', '.git/', 'build/', 'dist/', '.venv/')
        leaked = [n for n in names if n.startswith(forbidden_prefixes)]
        if leaked:
            errors.append(f'Forbidden/private paths leaked into archive: {leaked[:5]}')

        pyc_leaks = [n for n in names if '__pycache__/' in n or n.lower().endswith('.pyc')]
        if pyc_leaks:
            errors.append(f'Stray bytecode cache leaked into archive ({len(pyc_leaks)}): {pyc_leaks[:5]}')

        launcher_leaks = [
            n for n in names
            if n.startswith('python/Lib/site-packages/bin/') or n.startswith('python/Scripts/')
        ]
        if launcher_leaks:
            errors.append(f'Non-portable pip launcher binaries leaked into archive ({len(launcher_leaks)}): {launcher_leaks[:6]}')

        # Verify *.dist-info/RECORD files do not retain stale entries pointing to pruned launchers or missing files
        import csv as _csv
        import io as _io
        import posixpath as _posixpath
        stale_records: list[str] = []
        for n in sorted(names):
            if n.startswith('python/Lib/site-packages/') and n.endswith('.dist-info/RECORD'):
                try:
                    rec_text = archive.read(n).decode('utf-8', errors='replace')
                    for row in _csv.reader(_io.StringIO(rec_text)):
                        if not row:
                            continue
                        rel = row[0].strip().replace('\\', '/')
                        if not rel:
                            continue
                        target_arc = _posixpath.normpath(_posixpath.join('python/Lib/site-packages', rel))
                        if target_arc.endswith('/RECORD'):
                            continue
                        if ('/bin/' in target_arc or '/Scripts/' in target_arc or target_arc.startswith('bin/') or target_arc.startswith('Scripts/')) and target_arc not in names:
                            stale_records.append(f'{n} -> {rel}')
                            if len(stale_records) >= 10:
                                break
                except Exception:
                    pass
            if len(stale_records) >= 10:
                break
        if stale_records:
            errors.append(f'Stale dist-info RECORD launcher entries found ({len(stale_records)}): {stale_records[:6]}')

        # Deep host-path leak scan across archive entries (binaries & text, UTF-8 & UTF-16LE).
        def _expand_markers(values: list[str]) -> list[tuple[str, bytes]]:
            patterns: list[str] = []
            for env_val in values:
                if env_val and len(env_val) >= 6:
                    norm = env_val.rstrip('\\/')
                    for variant in (norm, norm.replace('\\', '/'), norm.replace('\\', '\\\\')):
                        if variant not in patterns:
                            patterns.append(variant)
            markers: list[tuple[str, bytes]] = []
            for pat in patterns:
                low = pat.lower()
                markers.append((pat, low.encode('utf-8', errors='ignore')))
                markers.append((pat + ' (utf-16le)', low.encode('utf-16le', errors='ignore')))
            return markers

        strict_markers = _expand_markers([
            'agent-bench-stage-',
            str(src_root),
            str(Path(sys.executable).parent),
        ])
        home_markers = _expand_markers([
            os.environ.get('USERPROFILE') or '',
            str(Path.home()),
        ])

        path_leaks: list[str] = []
        for n in sorted(names):
            n_low = n.lower()
            is_upstream_prebuilt_artifact = (
                n_low.startswith('python/')
                and (
                    n_low.endswith(('.pyd', '.dll'))
                    or n_low.endswith('.dist-info/delvewheel')
                    or n_low == 'python/lib/site-packages/numpy/__config__.py'
                )
            )
            markers = strict_markers if is_upstream_prebuilt_artifact else (strict_markers + home_markers)
            raw = archive.read(n)
            raw_lower = raw.lower()
            for label, needle in markers:
                if needle and needle in raw_lower:
                    path_leaks.append(f'{n} ({label})')
                    break
            if len(path_leaks) >= 10:
                break
        if path_leaks:
            errors.append(f'Host/staging path leaked into archive: {path_leaks}')

        if provenance_path is not None:
            raw_prov = provenance_path.read_bytes()
            raw_prov_low = raw_prov.lower()
            for label, needle in (strict_markers + home_markers):
                if needle and needle in raw_prov_low:
                    errors.append(f'Host/private path leaked into provenance manifest ({label})')
                    break
            try:
                prov = json.loads(raw_prov.decode('utf-8'))
            except Exception as exc:
                errors.append(f'Invalid provenance JSON: {exc}')
                prov = {}
            if isinstance(prov, dict):
                if prov.get('version') != expected_version:
                    errors.append(f"Provenance version mismatch: {prov.get('version')} != {expected_version}")
                arts = prov.get('artifacts') if isinstance(prov.get('artifacts'), dict) else {}
                inst_art = arts.get('installer') if isinstance(arts.get('installer'), dict) else {}
                port_art = arts.get('portable') if isinstance(arts.get('portable'), dict) else {}
                if inst_art.get('sha256') != expected_sums[setup_path.name]:
                    errors.append('Provenance installer SHA-256 mismatch')
                if port_art.get('sha256') != expected_sums[portable_path.name]:
                    errors.append('Provenance portable ZIP SHA-256 mismatch')
                inv = prov.get('inventory') if isinstance(prov.get('inventory'), dict) else {}
                if int(inv.get('archiveEntryCount') or -1) != len(names):
                    errors.append(f"Provenance archiveEntryCount mismatch: {inv.get('archiveEntryCount')} != {len(names)}")
                if verify_full_inventory:
                    if int(inv.get('runtimeExpectedCount') or -1) != runtime_expected_count:
                        errors.append(
                            f"Provenance runtimeExpectedCount mismatch: {inv.get('runtimeExpectedCount')} != {runtime_expected_count}"
                        )
                    prov_files = {
                        str(entry.get('path')): str(entry.get('sha256'))
                        for entry in (inv.get('runtimeFiles') or [])
                        if isinstance(entry, dict) and entry.get('path')
                    }
                    if set(prov_files) != set(expected_runtime_list):
                        errors.append('Provenance runtimeFiles set does not match release-files.txt')
                    else:
                        for item in expected_runtime_list:
                            if item in names and prov_files.get(item) != hashlib.sha256(archive.read(item)).hexdigest():
                                errors.append(f'Provenance runtime file digest mismatch: {item}')
                                break

        if require_embedded_python:
            if manifest.get('embeddedPython') is not True:
                errors.append('Manifest embeddedPython is not True')
            if manifest.get('embeddedPythonVersion') != EMBEDDED_PYTHON_VERSION:
                errors.append(
                    f"Manifest embeddedPythonVersion mismatch: {manifest.get('embeddedPythonVersion')} != {EMBEDDED_PYTHON_VERSION}"
                )
            for py_req in ('python/python.exe', 'python/pythonw.exe', f'python/python{PYTHON_VERSION[0]}{PYTHON_VERSION[1]}._pth'):
                if py_req not in names:
                    errors.append(f'Missing embedded Python runtime file: {py_req}')
            if not any(n.startswith('python/Lib/site-packages/fastapi/') for n in names):
                errors.append('Embedded Python site-packages missing fastapi')
            if portable_path.stat().st_size < 30 * 1024 * 1024:
                errors.append(f'Portable zip unexpectedly small for embedded Python build: {portable_path.stat().st_size} bytes')
            if setup_path.stat().st_size < 30 * 1024 * 1024:
                errors.append(f'Installer exe unexpectedly small for embedded Python build: {setup_path.stat().st_size} bytes')

    if errors:
        raise SystemExit('Release gate verification FAILED:\n  - ' + '\n  - '.join(errors))
    return {
        'ok': True,
        'entryCount': len(names),
        'runtimeExpectedCount': runtime_expected_count,
        'manifest': manifest,
        'checksums': expected_sums,
    }


def build(version: str, output_dir: Path, skip_host: bool = False,
          rebuild_host: bool = False,
          with_wheels: bool = False, refresh_wheels: bool = False,
          wheelhouse_dir: Path | None = None,
          with_embedded_python: bool = False,
          refresh_embedded_python: bool = False,
          embedded_python_zip: Path | None = None,
          release_gate: bool = False) -> dict[str, object]:
    if sys.platform != 'win32':
        raise SystemExit('The Windows installer can only be built on Windows.')
    _require_target_builder()
    if release_gate and not with_embedded_python:
        raise SystemExit('--release-gate requires --with-embedded-python so release packages are self-contained.')
    if not skip_host and (rebuild_host or not host_is_complete() or host_is_stale()):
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
    provenance_name = f'AgentBench-{version}-provenance.json'
    setup_path = output_dir / setup_name
    portable_path = output_dir / portable_name
    provenance_path = output_dir / provenance_name
    built_at = datetime.now(timezone.utc).isoformat(timespec='seconds')

    staging = Path(tempfile.mkdtemp(prefix='agent-bench-stage-', dir=str(ROOT / 'build')))
    try:
        stage_payload(staging, version, icon, wheelhouse, resolved_embedded_zip, built_at=built_at)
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

    with ZipFile(portable_path, 'r') as _zf:
        archive_entry_count = len(_zf.namelist())
    provenance_data = build_provenance_manifest(
        root=ROOT,
        version=version,
        built_at=built_at,
        include_host=include_host,
        embedded_python=resolved_embedded_zip is not None,
        setup_path=setup_path,
        portable_path=portable_path,
        archive_entry_count=archive_entry_count,
    )
    provenance_path.write_text(
        json.dumps(provenance_data, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
        newline='\n',
    )

    checksums = (
        f'{_sha256(setup_path)}  {setup_name}\n'
        f'{_sha256(portable_path)}  {portable_name}\n'
        f'{_sha256(provenance_path)}  {provenance_name}\n'
    )
    checksums_path = output_dir / 'SHA256SUMS.txt'
    checksums_path.write_text(checksums, encoding='utf-8', newline='\n')
    gate_info = verify_release_artifacts(
        setup_path,
        portable_path,
        checksums_path,
        expected_version=version,
        require_embedded_python=bool(with_embedded_python or release_gate),
        provenance_path=provenance_path,
        verify_full_inventory=True,
        source_root=ROOT,
        verify_embedded_payload=True,
    )
    result = {
        'version': version,
        'installer': str(setup_path),
        'portable': str(portable_path),
        'provenance': str(provenance_path),
        'checksums': str(checksums_path),
        'installerBytes': setup_path.stat().st_size,
        'portableBytes': portable_path.stat().st_size,
        'hasHost': include_host,
        'offlineWheels': wheelhouse is not None and resolved_embedded_zip is None,
        'embeddedPython': resolved_embedded_zip is not None,
        'gatePassed': gate_info['ok'],
        'archiveEntries': gate_info['entryCount'],
        'runtimeExpectedCount': gate_info['runtimeExpectedCount'],
    }
    print(f"Installer:  {setup_path} ({result['installerBytes']:,} bytes)", flush=True)
    print(f"Portable:   {portable_path} ({result['portableBytes']:,} bytes)", flush=True)
    print(f"Provenance: {result['provenance']}", flush=True)
    print(f"Checksums:  {result['checksums']}", flush=True)
    print(
        f"Gate OK:    entries={result['archiveEntries']} runtime={result['runtimeExpectedCount']} "
        f"embeddedPython={result['embeddedPython']}",
        flush=True,
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description='Build Agent Bench Windows installer')
    parser.add_argument('--version', default=APP_VERSION)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'dist')
    parser.add_argument('--skip-host', action='store_true',
                        help='Do not run host/build.ps1; package existing host files if complete')
    parser.add_argument('--rebuild-host', action='store_true',
                        help='Force running host/build.ps1 even if host files already exist')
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
    parser.add_argument('--release-gate', action='store_true',
                        help='Enforce strict release gate (requires embedded Python and full runtime verification)')
    args = parser.parse_args()
    if args.wheelhouse_dir and not (args.with_wheels or args.with_embedded_python):
        parser.error('--wheelhouse-dir requires --with-wheels or --with-embedded-python')
    if args.embedded_python_zip and not args.with_embedded_python:
        parser.error('--embedded-python-zip requires --with-embedded-python')
    build(args.version, args.output_dir.resolve(), skip_host=args.skip_host,
          rebuild_host=args.rebuild_host,
          with_wheels=args.with_wheels, refresh_wheels=args.refresh_wheels,
          wheelhouse_dir=args.wheelhouse_dir,
          with_embedded_python=args.with_embedded_python,
          refresh_embedded_python=args.refresh_embedded_python,
          embedded_python_zip=args.embedded_python_zip,
          release_gate=args.release_gate)


if __name__ == '__main__':
    main()
