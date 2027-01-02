"""Installer discovery, download metadata and desktop shortcut helpers.

The backend exposes these helpers to the local UI so users can download a
release installer or recreate the desktop shortcut without leaving the app.
Shortcut creation is always computed from trusted server-side paths; the
client cannot choose an arbitrary target or destination.
"""
from __future__ import annotations

import base64
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser

from version import APP_NAME, APP_VERSION, RELEASE_ASSET_PREFIX, RELEASE_REPO, PYTHON_REQUIREMENT

SHORTCUT_NAME = f'{APP_NAME}.lnk'
ROOT = Path(__file__).resolve().parent
LOCAL_DIST_DIR = ROOT / 'dist'
_SHA_CACHE: dict[tuple[str, int, int], str] = {}
_UPDATE_CACHE_TTL_SEC = 300.0
_UPDATE_CACHE: dict[str, object] | None = None


def release_asset_name(version: str = APP_VERSION) -> str:
    return f'{RELEASE_ASSET_PREFIX}-{version}-win-x64.exe'


def portable_asset_name(version: str = APP_VERSION) -> str:
    return f'AgentBench-{version}-win-x64.zip'


def release_page_url() -> str:
    return f'https://github.com/{RELEASE_REPO}/releases/latest'


def release_api_url() -> str:
    return f'https://api.github.com/repos/{RELEASE_REPO}/releases/latest'


def is_allowed_release_url(url: str | None) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme != 'https':
        return False
    host = (parsed.hostname or '').lower()
    if host != 'github.com':
        return False
    repo_prefix = f'/{RELEASE_REPO}/releases'.lower()
    path = parsed.path.lower()
    return path == repo_prefix or path.startswith(repo_prefix + '/')


def find_local_installer(root: Path | None = None) -> Path | None:
    """Return a locally built installer when one exists.

    AGENT_BENCH_INSTALLER is an explicit local override (useful in tests and
    development); otherwise only the project's dist/ directory is inspected.
    """
    override = os.environ.get('AGENT_BENCH_INSTALLER')
    if override:
        candidate = Path(override).expanduser()
        return candidate.resolve() if candidate.is_file() else None
    base = Path(root) if root is not None else ROOT
    dist = base / 'dist'
    exact = dist / release_asset_name()
    if exact.is_file():
        return exact
    if dist.is_dir():
        candidates = sorted(
            (p for p in dist.glob(f'{RELEASE_ASSET_PREFIX}-*.exe') if p.is_file()),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        if candidates:
            return candidates[0]
    return None


def _sha256(path: Path) -> str:
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _SHA_CACHE.get(key)
    if cached:
        return cached
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    value = digest.hexdigest()
    _SHA_CACHE[key] = value
    return value


def desktop_directory(override: str | os.PathLike[str] | None = None) -> Path:
    if override:
        return Path(os.path.abspath(os.path.expandvars(os.path.expanduser(os.fspath(override)))))
    configured = os.environ.get('AGENT_BENCH_DESKTOP_DIR')
    if configured:
        return Path(os.path.abspath(os.path.expandvars(os.path.expanduser(configured))))
    if sys.platform == 'win32':
        try:
            buf = ctypes.create_unicode_buffer(260)
            # CSIDL_DESKTOPDIRECTORY = 0x0010; honors OneDrive/roaming desktops.
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except Exception:
            pass
    return Path(os.path.abspath(str(Path.home() / 'Desktop')))


def desktop_shortcut_path(root: Path | None = None,
                          desktop_override: str | os.PathLike[str] | None = None) -> Path:
    return desktop_directory(desktop_override) / SHORTCUT_NAME


def _normalize_path(path: str | os.PathLike[str]) -> str:
    return os.path.abspath(os.path.expandvars(os.fspath(path))).rstrip('\\/')


def _is_reparse_stat(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, 'st_file_attributes', 0)
    return bool(attrs & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def _is_reparse_or_link(path: str | os.PathLike[str]) -> bool:
    try:
        return _is_reparse_stat(os.lstat(path))
    except OSError:
        return False


def _is_regular_file_no_reparse(path: str | os.PathLike[str]) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not _is_reparse_stat(info)


def _is_normal_dir(path: str | os.PathLike[str]) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not _is_reparse_stat(info)


def _ensure_path_chain_no_reparse(path: str | os.PathLike[str]) -> None:
    current = os.path.abspath(os.path.expandvars(os.fspath(path)))
    while True:
        if os.path.lexists(current) and _is_reparse_or_link(current):
            raise OSError(f'路径包含符号链接、junction 或重解析点，拒绝访问：{current}')
        parent = os.path.dirname(current)
        if not parent or parent == current:
            break
        current = parent


def _paths_equal_or_under(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    try:
        candidate = os.path.normcase(_normalize_path(path))
        base = os.path.normcase(_normalize_path(root))
    except (OSError, ValueError):
        return False
    if candidate == base:
        return True
    prefix = base if base.endswith(os.sep) else base + os.sep
    return candidate.startswith(prefix)


def _paths_overlap(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    return _paths_equal_or_under(left, right) or _paths_equal_or_under(right, left)


def _try_remove_empty_dir(path: Path) -> None:
    try:
        if _is_normal_dir(path):
            path.rmdir()
    except OSError:
        pass


def _shortcut_candidate_path(desktop: Path, index: int) -> Path:
    if index == 1:
        return desktop / SHORTCUT_NAME
    return desktop / f'{Path(SHORTCUT_NAME).stem} ({index}).lnk'


def _shortcut_matches_spec(path: str | os.PathLike[str], spec: dict[str, str]) -> bool:
    try:
        _ensure_path_chain_no_reparse(path)
        if not _is_regular_file_no_reparse(path):
            return False
        data = read_shortcut(path)
        target = str(data.get('target') or '')
        arguments = str(data.get('arguments') or '')
        working_directory = str(data.get('workingDirectory') or '')
        description = str(data.get('description') or '')
        icon_location = str(data.get('iconLocation') or '')
        if not target or not os.path.isabs(target):
            return False
        if os.path.normcase(os.path.abspath(target)) != os.path.normcase(os.path.abspath(spec['target'])):
            return False
        if arguments != spec['arguments']:
            return False
        if not working_directory:
            return False
        if os.path.normcase(os.path.abspath(working_directory)) != os.path.normcase(
                os.path.abspath(spec['workingDirectory'])):
            return False
        if not description.startswith(APP_NAME):
            return False
        expected_icon = os.path.normcase(os.path.abspath(spec['icon']))
        actual_icon = icon_location.split(',', 1)[0].strip()
        if not actual_icon or os.path.normcase(os.path.abspath(actual_icon)) != expected_icon:
            return False
        return True
    except Exception:
        return False


def _select_shortcut_path(desktop: Path) -> Path:
    canonical = _shortcut_candidate_path(desktop, 1)
    _ensure_path_chain_no_reparse(canonical)
    if not os.path.lexists(canonical):
        return canonical
    if _is_reparse_or_link(canonical) or _is_normal_dir(canonical) or not _is_regular_file_no_reparse(canonical):
        raise OSError(f'快捷方式最终目标存在目录或链接，拒绝覆盖：{canonical}')
    for index in range(2, 1000):
        candidate = _shortcut_candidate_path(desktop, index)
        _ensure_path_chain_no_reparse(candidate)
        if not os.path.lexists(candidate):
            return candidate
        if _is_reparse_or_link(candidate) or _is_normal_dir(candidate) or not _is_regular_file_no_reparse(candidate):
            raise OSError(f'快捷方式最终目标存在目录或链接，拒绝覆盖：{candidate}')
        # Existing regular files are always preserved; use the next unused name.
    raise OSError(f'同名快捷方式文件已占用且没有可用的安全新名称：{canonical}')


def _prepare_shortcut_commit_path(desktop: Path, planned: Path | None) -> Path:
    if planned is not None:
        try:
            full = Path(os.path.abspath(planned))
            if os.path.normcase(str(full.parent)) == os.path.normcase(str(desktop)):
                _ensure_path_chain_no_reparse(full)
                if not os.path.lexists(full):
                    return full
                if (_is_reparse_or_link(full) or _is_normal_dir(full)
                        or not _is_regular_file_no_reparse(full)):
                    raise OSError(f'快捷方式最终目标存在目录或链接，拒绝覆盖：{full}')
                # A regular file appeared after preflight; preserve it and choose another name.
        except OSError:
            raise
        except Exception:
            pass
    return _select_shortcut_path(desktop)


def _validate_written_shortcut(path: Path, spec: dict[str, str]) -> bool:
    return _shortcut_matches_spec(path, spec)


def _python_launcher(root: Path | None = None) -> Path:
    if root is not None:
        for base in (root / 'python', root / '.venv' / 'Scripts'):
            for name in ('pythonw.exe', 'python.exe'):
                candidate = base / name
                try:
                    _ensure_path_chain_no_reparse(candidate)
                except OSError:
                    continue
                if _is_regular_file_no_reparse(candidate):
                    return candidate
        info = _read_install_info_json(root)
        if isinstance(info, dict):
            lt = info.get('launchTarget')
            if isinstance(lt, str) and lt.strip() and os.path.isabs(lt.strip()):
                lt_path = Path(os.path.abspath(lt.strip()))
                if lt_path.name.lower() in ('pythonw.exe', 'python.exe'):
                    try:
                        _ensure_path_chain_no_reparse(lt_path)
                        if _is_regular_file_no_reparse(lt_path):
                            return lt_path
                    except OSError:
                        pass
    exe = Path(os.path.abspath(sys.executable))
    if sys.platform == 'win32':
        sibling = exe.with_name('pythonw.exe')
        if _is_regular_file_no_reparse(sibling):
            return sibling
    return exe


def launcher_command(root: Path | None = None) -> dict[str, str]:
    base = Path(os.path.abspath(os.path.expandvars(os.fspath(root if root is not None else ROOT))))
    target = _python_launcher(base)
    run_demo = base / 'run_demo.py'
    arguments = f'-E -s -X utf8 "{run_demo}" --installed'
    icon_candidates = (
        base / 'AgentBench.ico',
        base / 'installer' / 'AgentBench.ico',
        base / 'app' / 'agent-bench.ico',
        base / 'host' / 'BenchWebViewHost.exe',
    )
    icon = next((candidate for candidate in icon_candidates if _is_regular_file_no_reparse(candidate)), target)
    return {
        'target': str(target),
        'arguments': arguments,
        'workingDirectory': str(base),
        'description': f'{APP_NAME} · 本地 AI 编程助手监控与模型评测',
        'icon': str(icon),
    }


def _protected_app_roots(root: Path | None = None) -> list[Path]:
    base = Path(os.path.abspath(os.path.expandvars(os.fspath(root if root is not None else ROOT))))
    roots = [base]
    info_path = base / 'install-info.json'
    try:
        if _is_regular_file_no_reparse(info_path):
            _ensure_path_chain_no_reparse(info_path)
            data = json.loads(info_path.read_text('utf-8'))
            for key in ('installDir', 'requestedInstallDir'):
                value = data.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                candidate = Path(os.path.abspath(os.path.expandvars(value.strip())))
                candidate_key = os.path.normcase(_normalize_path(candidate))
                if any(candidate_key == os.path.normcase(_normalize_path(existing))
                       for existing in roots):
                    continue
                roots.append(candidate)
    except Exception:
        pass
    return roots


def _app_root(root: Path | None = None) -> Path:
    return Path(os.path.abspath(os.path.expandvars(os.fspath(root if root is not None else ROOT))))


def shortcut_status(root: Path | None = None,
                    desktop_override: str | os.PathLike[str] | None = None) -> dict[str, object]:
    canonical = desktop_shortcut_path(root, desktop_override)
    desktop = canonical.parent
    chosen = canonical
    exists = False
    try:
        base = _app_root(root)
        _ensure_path_chain_no_reparse(desktop)
        spec = launcher_command(base)
        matches: list[Path] = []
        for index in range(1, 1000):
            candidate = _shortcut_candidate_path(desktop, index)
            if not os.path.lexists(candidate):
                continue
            _ensure_path_chain_no_reparse(candidate)
            if _shortcut_matches_spec(candidate, spec):
                matches.append(candidate)
        if matches:
            chosen = matches[-1]
            exists = True
    except Exception:
        chosen = canonical
        exists = False
    return {
        'supported': sys.platform == 'win32',
        'name': chosen.name,
        'path': str(chosen),
        'exists': exists,
    }


def installer_info(root: Path | None = None) -> dict[str, object]:
    base = Path(root) if root is not None else ROOT
    artifact = find_local_installer(base)
    artifact_info: dict[str, object] = {
        'localArtifact': artifact is not None,
        'artifactName': artifact.name if artifact else None,
        'sizeBytes': artifact.stat().st_size if artifact else None,
        'sha256': _sha256(artifact) if artifact else None,
    }
    return {
        'ok': True,
        'appName': APP_NAME,
        'version': APP_VERSION,
        'assetName': release_asset_name(),
        'portableAssetName': portable_asset_name(),
        'releaseUrl': release_page_url(),
        'downloadUrl': '/api/installer/download',
        'pythonRequirement': PYTHON_REQUIREMENT,
        **artifact_info,
        'desktopShortcut': shortcut_status(base),
    }


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _decode_process_output(data: bytes) -> str:
    for encoding in ('utf-8', 'mbcs', 'cp936'):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode('utf-8', errors='replace')


def _run_powershell(script: str, timeout: int = 30) -> subprocess.CompletedProcess[bytes]:
    encoded = base64.b64encode(script.encode('utf-16le')).decode('ascii')
    return subprocess.run(
        ['powershell', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
        capture_output=True, timeout=timeout,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )


def _create_shortcut_powershell(path: Path, spec: dict[str, str]) -> None:
    script = (
        "$ErrorActionPreference='Stop';"
        "$w=New-Object -ComObject WScript.Shell;"
        f"$s=$w.CreateShortcut({_ps_quote(str(path))});"
        f"$s.TargetPath={_ps_quote(spec['target'])};"
        f"$s.Arguments={_ps_quote(spec['arguments'])};"
        f"$s.WorkingDirectory={_ps_quote(spec['workingDirectory'])};"
        f"$s.Description={_ps_quote(spec['description'])};"
        f"$s.IconLocation={_ps_quote(spec['icon'] + ',0')};"
        "$s.Save();"
    )
    result = _run_powershell(script)
    if result.returncode != 0:
        detail = _decode_process_output(result.stderr or result.stdout or b'').strip()
        raise OSError(f'PowerShell shortcut creation failed: {detail}')


def _notify_shell_shortcut_created(path: Path) -> None:
    if sys.platform != 'win32':
        return
    try:
        full = os.path.abspath(os.fspath(path))
        parent = os.path.dirname(full)
        sh_notify = ctypes.windll.shell32.SHChangeNotify
        sh_notify.argtypes = [ctypes.c_long, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_void_p]
        sh_notify.restype = None
        flags = 0x0005 | 0x1000  # SHCNF_PATHW | SHCNF_FLUSH
        sh_notify(0x00000002, flags, full, None)  # SHCNE_CREATE
        sh_notify(0x00002000, flags, full, None)  # SHCNE_UPDATEITEM
        if parent:
            sh_notify(0x00001000, flags, parent, None)  # SHCNE_UPDATEDIR
    except Exception:
        pass


def create_desktop_shortcut(root: Path | None = None,
                            desktop_override: str | os.PathLike[str] | None = None) -> dict[str, object]:
    if sys.platform != 'win32':
        raise RuntimeError('桌面快捷方式仅支持 Windows。')
    base = _app_root(root)
    _ensure_path_chain_no_reparse(base)
    if not _is_normal_dir(base):
        raise OSError(f'应用目录不是普通目录，拒绝创建快捷方式：{base}')
    run_demo = base / 'run_demo.py'
    _ensure_path_chain_no_reparse(run_demo)
    if not _is_regular_file_no_reparse(run_demo):
        raise OSError(f'缺少安全的启动脚本：{run_demo}')
    spec = launcher_command(base)
    target = Path(spec['target'])
    if not os.path.isabs(spec['target']):
        raise OSError(f'Python 启动程序路径无效：{target}')
    _ensure_path_chain_no_reparse(target)
    if not _is_regular_file_no_reparse(target):
        raise OSError(f'找不到安全的 Python 启动程序：{target}')
    destination = desktop_shortcut_path(base, desktop_override)
    desktop = destination.parent
    _ensure_path_chain_no_reparse(desktop)
    for protected in _protected_app_roots(base):
        if _paths_overlap(desktop, protected):
            raise OSError(f'快捷方式目录与应用目录或原安装目录重叠，拒绝写入：{desktop}')
    desktop_existed = os.path.lexists(desktop)
    if desktop_existed and not _is_normal_dir(desktop):
        raise OSError(f'快捷方式目录不是普通目录，拒绝写入：{desktop}')
    planned_path = _select_shortcut_path(desktop)
    _ensure_path_chain_no_reparse(planned_path)

    created_desktop = False
    created_final = False
    final_path: Path | None = planned_path
    temp_path: Path | None = None
    try:
        if not desktop_existed:
            _ensure_path_chain_no_reparse(desktop)
            desktop.mkdir(parents=True, exist_ok=True)
            created_desktop = True
        _ensure_path_chain_no_reparse(desktop)
        if not _is_normal_dir(desktop):
            raise OSError(f'快捷方式目录创建后校验失败：{desktop}')
        final_path = _prepare_shortcut_commit_path(desktop, planned_path)
        _ensure_path_chain_no_reparse(final_path)
        temp_path = desktop / f'.AgentBench-{uuid.uuid4().hex}.lnk'
        _ensure_path_chain_no_reparse(temp_path)
        if os.path.lexists(temp_path):
            raise OSError(f'快捷方式临时目标已存在，拒绝覆盖：{temp_path}')
        _create_shortcut_powershell(temp_path, spec)
        if not _validate_written_shortcut(temp_path, spec):
            raise OSError('快捷方式写入后回读校验失败。')

        committed_path: Path | None = None
        for attempt in range(16):
            if attempt > 0:
                final_path = _select_shortcut_path(desktop)
                _ensure_path_chain_no_reparse(final_path)
            if os.path.lexists(final_path):
                if (_is_reparse_or_link(final_path) or _is_normal_dir(final_path)
                        or not _is_regular_file_no_reparse(final_path)):
                    raise OSError(f'快捷方式最终目标存在目录或链接，拒绝覆盖：{final_path}')
                final_path = _select_shortcut_path(desktop)
                continue
            try:
                os.rename(temp_path, final_path)  # non-overwriting on Windows
            except FileExistsError:
                continue
            except OSError:
                if os.path.lexists(final_path):
                    continue
                raise
            temp_path = None
            created_final = True
            committed_path = final_path
            break
        if committed_path is None or temp_path is not None:
            raise OSError('快捷方式目标在写入期间被占用，拒绝覆盖已有文件。')
        final_path = committed_path
        _ensure_path_chain_no_reparse(final_path)
        if not _is_regular_file_no_reparse(final_path) or not _validate_written_shortcut(final_path, spec):
            raise OSError(f'快捷方式最终文件回读校验失败：{final_path}')
        _notify_shell_shortcut_created(final_path)
        return {
            'ok': True,
            'path': str(final_path),
            'name': final_path.name,
            'target': spec['target'],
            'arguments': spec['arguments'],
            'workingDirectory': spec['workingDirectory'],
            'description': spec['description'],
            'icon': spec['icon'],
            'createdAt': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'exists': True,
        }
    except Exception:
        if temp_path is not None:
            try:
                if os.path.lexists(temp_path) and _is_regular_file_no_reparse(temp_path):
                    os.unlink(temp_path)
            except OSError:
                pass
        if created_final and final_path is not None:
            try:
                if _is_regular_file_no_reparse(final_path):
                    os.unlink(final_path)
            except OSError:
                pass
        if created_desktop:
            _try_remove_empty_dir(desktop)
        raise


def read_shortcut(path: str | os.PathLike[str]) -> dict[str, str]:
    """Read back a .lnk file so tests and diagnostics verify what Windows sees."""
    if sys.platform != 'win32':
        raise RuntimeError('读取快捷方式仅支持 Windows。')
    script = (
        "$ErrorActionPreference='Stop';"
        "$w=New-Object -ComObject WScript.Shell;"
        f"$s=$w.CreateShortcut({_ps_quote(str(path))});"
        "$o=[ordered]@{target=[string]$s.TargetPath;arguments=[string]$s.Arguments;"
        "workingDirectory=[string]$s.WorkingDirectory;description=[string]$s.Description;"
        "iconLocation=[string]$s.IconLocation};"
        "$json=$o|ConvertTo-Json -Compress;"
        "[Console]::Out.Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))"
    )
    result = _run_powershell(script)
    if result.returncode != 0:
        detail = _decode_process_output(result.stderr or result.stdout or b'').strip()
        raise OSError(f'PowerShell shortcut readback failed: {detail}')
    try:
        data = json.loads(base64.b64decode(result.stdout.strip()).decode('utf-8'))
    except Exception as exc:
        raise OSError(f'PowerShell shortcut readback returned invalid data: {exc}') from exc
    return {
        key: str(data.get(key, ''))
        for key in ('target', 'arguments', 'workingDirectory', 'description', 'iconLocation')
    }


def _normalize_version(raw: str | None) -> str:
    text = str(raw or '').strip()
    if text.startswith(('v', 'V')):
        text = text[1:].strip()
    return text


def _parse_version_parts(raw: str | None) -> tuple[tuple[int, ...], str]:
    text = _normalize_version(raw)
    if not text:
        return (), ''
    no_build = text.split('+', 1)[0]
    core, _, prerelease = no_build.partition('-')
    nums = tuple(int(part) for part in re.findall(r'\d+', core))
    return nums, prerelease.strip().lower()


def is_newer_version(latest: str | None, current: str | None = APP_VERSION) -> bool:
    latest_nums, latest_pre = _parse_version_parts(latest)
    current_nums, current_pre = _parse_version_parts(current)
    if not latest_nums or not current_nums:
        return False
    width = max(len(latest_nums), len(current_nums))
    padded_latest = latest_nums + (0,) * (width - len(latest_nums))
    padded_current = current_nums + (0,) * (width - len(current_nums))
    if padded_latest != padded_current:
        return padded_latest > padded_current
    if current_pre and not latest_pre:
        return True
    if not current_pre and latest_pre:
        return False
    return latest_pre > current_pre


def _select_windows_installer_asset(assets: object, latest_version: str) -> tuple[str | None, str | None]:
    if not isinstance(assets, list):
        return None, None
    expected = release_asset_name(latest_version).lower() if latest_version else ''
    prefix = f'{RELEASE_ASSET_PREFIX}-'.lower()
    valid_assets: list[tuple[str, str]] = []
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        url = str(item.get('browser_download_url') or '').strip()
        if name and is_allowed_release_url(url):
            valid_assets.append((name, url))
    for name, url in valid_assets:
        if expected and name.lower() == expected:
            return name, url
    for name, url in valid_assets:
        lower = name.lower()
        if lower.startswith(prefix) and lower.endswith('.exe'):
            return name, url
    for name, url in valid_assets:
        if name.lower().endswith('.exe'):
            return name, url
    return None, None


def _fetch_latest_release(timeout: float = 8.0, current_version: str = APP_VERSION) -> dict[str, object]:
    request = urllib.request.Request(  # noqa: S310 - fixed HTTPS GitHub API endpoint
        release_api_url(),
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': f'{APP_NAME.replace(" ", "")}/{current_version}',
        },
    )
    try:
        from app import tls_http as _TLS
        opener = lambda r, timeout=timeout: _TLS.urlopen_secure(r, timeout=timeout, urlopen_fn=urllib.request.urlopen)
    except Exception:
        opener = urllib.request.urlopen
    with opener(request, timeout=timeout) as response:
        raw = response.read().decode('utf-8')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('GitHub Release 响应格式异常')
    return data


def clear_update_cache() -> None:
    global _UPDATE_CACHE
    _UPDATE_CACHE = None


def offline_update_check_payload(current_version: str = APP_VERSION) -> dict[str, object]:
    """Structured offline response returned when update checks are disabled (Demo/Capture/Smoke)."""
    return {
        'ok': False,
        'offline': True,
        'blocked': True,
        'reason': 'offline_mode',
        'currentVersion': current_version,
        'latestVersion': None,
        'hasUpdate': False,
        'assetName': None,
        'downloadUrl': None,
        'releaseUrl': release_page_url(),
        'directInstaller': False,
        'checkedAt': None,
        'cached': False,
        'error': '离线演示模式不联网检查更新；请切换到实时模式（--live）或安装版后再试。',
    }


def check_for_updates(force: bool = False, timeout: float = 8.0,
                      current_version: str = APP_VERSION,
                      *, allow_network: bool = True) -> dict[str, object]:
    global _UPDATE_CACHE
    if not allow_network:
        return offline_update_check_payload(current_version=current_version)
    now = time.monotonic()
    if (not force and isinstance(_UPDATE_CACHE, dict)
            and _UPDATE_CACHE.get('currentVersion') == current_version
            and (now - float(_UPDATE_CACHE.get('_monotonic', 0.0))) < _UPDATE_CACHE_TTL_SEC):
        cached_payload = dict(_UPDATE_CACHE['payload'])  # type: ignore[arg-type]
        cached_payload['cached'] = True
        return cached_payload

    checked_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    try:
        release = _fetch_latest_release(timeout=timeout, current_version=current_version)
    except urllib.error.HTTPError as exc:
        return {
            'ok': False,
            'currentVersion': current_version,
            'latestVersion': None,
            'hasUpdate': False,
            'assetName': None,
            'downloadUrl': None,
            'releaseUrl': release_page_url(),
            'directInstaller': False,
            'checkedAt': checked_at,
            'cached': False,
            'error': f'检查更新失败（HTTP {exc.code}）',
        }
    except Exception as exc:
        return {
            'ok': False,
            'currentVersion': current_version,
            'latestVersion': None,
            'hasUpdate': False,
            'assetName': None,
            'downloadUrl': None,
            'releaseUrl': release_page_url(),
            'directInstaller': False,
            'checkedAt': checked_at,
            'cached': False,
            'error': f'检查更新失败：{exc}',
        }

    raw_tag = str(release.get('tag_name') or release.get('name') or '').strip()
    latest_version = _normalize_version(raw_tag)
    raw_release_url = str(release.get('html_url') or '').strip()
    release_url = raw_release_url if is_allowed_release_url(raw_release_url) else release_page_url()
    asset_name, asset_url = _select_windows_installer_asset(release.get('assets'), latest_version)
    has_update = bool(latest_version) and is_newer_version(latest_version, current_version)
    payload: dict[str, object] = {
        'ok': True,
        'currentVersion': current_version,
        'latestVersion': latest_version or current_version,
        'hasUpdate': has_update,
        'assetName': asset_name,
        'downloadUrl': asset_url or release_url,
        'releaseUrl': release_url,
        'directInstaller': bool(asset_url),
        'checkedAt': checked_at,
        'cached': False,
    }
    _UPDATE_CACHE = {
        'currentVersion': current_version,
        '_monotonic': now,
        'payload': dict(payload),
    }
    return payload


def open_release_page(url: str | None = None) -> str:
    if url is not None:
        candidate = url.strip()
        if not is_allowed_release_url(candidate):
            raise ValueError('仅允许打开当前项目 GitHub Releases 下载地址。')
        destination = candidate
    else:
        destination = release_page_url()
    try:
        opened = webbrowser.open(destination)
    except Exception as exc:
        raise OSError(f'无法调用系统浏览器：{exc}') from exc
    if not opened:
        raise OSError('系统浏览器未能打开安装包下载页。')
    return destination


def user_home() -> Path:
    """Return the launcher's persistent home without resolving away junctions."""
    configured = os.environ.get('AGENT_BENCH_HOME', '').strip()
    home = Path(configured).expanduser() if configured else (
        Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'AgentBench')
    return Path(os.path.abspath(home))


_SETTINGS = ('appearance.json', 'custom_providers.json')


def prepare_user_data(root: Path, home: Path, *, installed: bool) -> None:
    """Keep packaged preferences outside the removable application tree.

    Seed only missing files from this installation, never replace a newer
    persistent file, import a different installation or read the keychain.
    """
    data = home / 'data'
    _ensure_path_chain_no_reparse(data)
    if installed and (root / 'install-info.json').is_file() and _paths_overlap(root, data):
        raise ValueError('安装目录与用户数据目录重叠，请指定独立的 AGENT_BENCH_HOME。')
    data.mkdir(parents=True, exist_ok=True)
    if not installed:
        return
    for name in _SETTINGS:
        if name == 'custom_providers.json' and os.environ.get('AGENT_BENCH_PROVIDERS_FILE', '').strip():
            continue
        source, dest = root / name, data / name
        _ensure_path_chain_no_reparse(dest)
        if dest.exists() or not _is_regular_file_no_reparse(source):
            continue
        _ensure_path_chain_no_reparse(source)
        raw = source.read_bytes()
        # A concurrent first launch must not observe half-written settings.
        with tempfile.NamedTemporaryFile(dir=data, delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(raw)
        try:
            try:
                # Windows rename is exclusive, also on volumes without hard links.
                if os.name == 'nt':
                    tmp.rename(dest)
                else:
                    os.link(tmp, dest)
            except FileExistsError:
                pass
        finally:
            tmp.unlink(missing_ok=True)


def _is_safe_removable_dir(path: Path) -> bool:
    try:
        resolved = Path(os.path.abspath(os.path.expandvars(os.fspath(path))))
        if resolved == resolved.parent:
            return False
        home = Path(os.path.abspath(os.path.expanduser('~')))
        if os.path.normcase(str(resolved)) == os.path.normcase(str(home)):
            return False
        if (resolved / '.git').exists():
            return False
        _ensure_path_chain_no_reparse(resolved)
        return True
    except Exception:
        return False


def _read_install_info_json(base: Path) -> dict[str, object] | None:
    info_path = base / 'install-info.json'
    try:
        if not _is_regular_file_no_reparse(info_path):
            return None
        _ensure_path_chain_no_reparse(info_path)
        data = json.loads(info_path.read_text('utf-8'))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _checked_data_dir(base: Path, data_dir: Path | None) -> Path | None:
    if data_dir is None:
        return None
    path = Path(os.path.abspath(data_dir))
    if (path != user_home() / 'data' or _paths_overlap(path, base)
            or os.path.expandvars(str(path)) != str(path)
            or not _is_normal_dir(path) or not _is_safe_removable_dir(path)
            or not _is_regular_file_no_reparse(path / 'bench.sqlite3')):
        return None
    return path


def _managed_data_files(data: Path) -> list[Path]:
    """Only the app's own files. Never recursively remove a shared data tree."""
    paths = [data / name for name in (*_SETTINGS, 'custom_providers.json.lock',
                                      'model-catalog.json', 'fingerprint-state.json')]
    for db in ('bench.sqlite3', 'version-audit.sqlite3', 'service-audit.sqlite3'):
        paths.extend(data / (db + suffix) for suffix in ('', '-journal', '-wal', '-shm'))
    for directory in (data, data / 'fingerprint-local-v1'):
        _ensure_path_chain_no_reparse(directory)
        paths.extend(directory / name for name in (
            'ident-runs.json', 'specific-runs.json', 'ident-snapshots.json',
            'custom-fingerprint-bank.json', 'fingerprint-groups.json', 'model-profile-overrides.json'))
        banks = directory / 'bank-updates'
        _ensure_path_chain_no_reparse(banks)
        if _is_normal_dir(banks):
            paths.extend(p for p in banks.iterdir() if re.fullmatch(
                r'state\.json|shared_detector-[a-f0-9]{12}\.bin|tokenizer_bank-[a-f0-9]{12}\.json', p.name))
    for path in paths:
        if os.path.lexists(path) and not _is_regular_file_no_reparse(path):
            raise ValueError('检测到数据链接或异常文件，已中止清除，请先核对数据目录。')
    return [p for p in paths if p.is_file()]


def uninstall_info(root: Path | None = None,
                   data_dir: Path | None = None) -> dict[str, object]:
    base = _app_root(root)
    info = _read_install_info_json(base)
    can_uninstall = True
    reason = ''
    if (base / '.git').exists():
        can_uninstall = False
        reason = '当前正从源码目录运行，为防止误删开发仓库，仅支持卸载通过安装包部署的实例。'
    elif info is None:
        can_uninstall = False
        reason = '当前目录未检测到安装记录（install-info.json），不支持自动卸载。'
    elif (info.get('app') != APP_NAME or not isinstance(info.get('installDir'), str)
          or Path(info['installDir']) != base or not _is_regular_file_no_reparse(base / 'run_demo.py')
          or not _is_safe_removable_dir(base)):
        can_uninstall = False
        reason = '当前安装目录不满足安全卸载校验条件，已中止卸载。'
    elif _paths_overlap(base, user_home() / 'data') or (
            data_dir is not None and _paths_overlap(base, data_dir)):
        can_uninstall = False
        reason = '安装目录和用户数据重叠，不能保证保留数据，已中止卸载。'

    shortcut_path = ''
    shortcut_exists = False
    if info and isinstance(info.get('shortcut'), str) and info['shortcut'].strip():
        candidate = Path(os.path.abspath(os.path.expandvars(info['shortcut'].strip())))
        if (candidate.suffix.lower() == '.lnk' and can_uninstall
                and _shortcut_matches_spec(candidate, launcher_command(base))):
            shortcut_path = str(candidate)
            shortcut_exists = os.path.lexists(candidate)
    if not shortcut_exists:
        try:
            st = shortcut_status(base)
            if st.get('exists') and isinstance(st.get('path'), str):
                shortcut_path = st['path']
                shortcut_exists = True
        except Exception:
            pass

    resolved_data = _checked_data_dir(base, data_dir)
    if can_uninstall and resolved_data is None:
        can_uninstall = False
        reason = '无法确认持久数据目录，已中止卸载。'

    return {
        'ok': True,
        'canUninstall': can_uninstall,
        'reason': reason,
        'installDir': str(base),
        'shortcutPath': shortcut_path,
        'shortcutExists': shortcut_exists,
        'dataDir': str(resolved_data) if resolved_data else '',
        'dataDirExists': resolved_data is not None,
    }


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def trigger_uninstall(root: Path | None = None,
                      data_dir: Path | None = None,
                      remove_data: bool = False) -> dict[str, object]:
    if sys.platform != 'win32':
        raise RuntimeError('自动卸载仅支持 Windows 平台。')
    if type(remove_data) is not bool:
        raise ValueError('需要明确确认是否清除数据。')
    details = uninstall_info(root, data_dir)
    if not details.get('canUninstall'):
        raise ValueError(str(details.get('reason') or '当前实例不支持自动卸载。'))

    install_dir = Path(str(details['installDir']))
    data = _checked_data_dir(install_dir, data_dir)
    if data is None:
        raise ValueError('无法确认数据目录，已中止卸载。')
    if not remove_data:
        prepare_user_data(install_dir, data.parent, installed=True)
    target_data_dir = str(data) if remove_data else ''
    files = _managed_data_files(data) if remove_data else []

    install_prefix = str(install_dir).rstrip('\\/') + '\\'
    pid = os.getpid()
    script_path = Path(tempfile.gettempdir()) / f'agent-bench-uninstall-{uuid.uuid4().hex}.ps1'
    ps_lines = [
        '$ErrorActionPreference = "SilentlyContinue"',
        f'$backendPid = {pid}',
        f'$installDir = {_ps_single_quote(str(install_dir))}',
        f'$installPrefix = {_ps_single_quote(install_prefix)}',
        f'$dataDir = {_ps_single_quote(target_data_dir)}',
        '$dataFiles = @(' + ','.join(_ps_single_quote(str(p)) for p in files) + ')',
        'function Test-PlainPath([string]$path) {',
        '  while ($path) {',
        '    $entry = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue',
        '    if (!$entry -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }',
        '    $path = [IO.Path]::GetDirectoryName($entry.FullName)',
        '  }',
        '  return $true',
        '}',
        'for ($i = 0; $i -lt 40; $i++) {',
        '  $alive = Get-Process -Id $backendPid -ErrorAction SilentlyContinue',
        '  if (-not $alive) { break }',
        '  Start-Sleep -Milliseconds 250',
        '}',
        'if ($alive -or !(Test-PlainPath $installDir)) { exit 1 }',
        '$hosts = Get-Process -Name "BenchWebViewHost" -ErrorAction SilentlyContinue',
        'foreach ($h in $hosts) {',
        '  try {',
        '    if ($h.Path -and $h.Path.StartsWith($installPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {',
        '      Stop-Process -Id $h.Id -Force -ErrorAction SilentlyContinue',
        '    }',
        '  } catch {}',
        '}',
        'Start-Sleep -Milliseconds 400',
        'for ($r = 0; $r -lt 20; $r++) {',
        '  if (-not (Test-Path -LiteralPath $installDir)) { break }',
        '  Remove-Item -LiteralPath $installDir -Recurse -Force -ErrorAction SilentlyContinue',
        '  if (-not (Test-Path -LiteralPath $installDir)) { break }',
        '  Start-Sleep -Milliseconds 500',
        '}',
        'if ($dataDir -and (Test-PlainPath $dataDir) -and !(Test-Path -LiteralPath $installDir)) {',
        '  foreach ($file in $dataFiles) {',
        '    if ((Test-PlainPath $file) -and [IO.File]::Exists($file)) {',
        '      Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue',
        '    }',
        '  }',
        '  foreach ($suffix in @("fingerprint-local-v1/bank-updates","fingerprint-local-v1","bank-updates","")) {',
        '    $dir = [IO.Path]::Combine($dataDir, $suffix)',
        '    if (Test-PlainPath $dir) { try { [IO.Directory]::Delete($dir, $false) } catch {} }',
        '  }',
        '}',
        'Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue',
    ]
    with script_path.open('x', encoding='utf-8-sig', newline='') as script:
        script.write('\r\n'.join(ps_lines) + '\r\n')

    ps_candidate = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    powershell_exe = str(ps_candidate) if ps_candidate.is_file() else 'powershell.exe'
    # Do not combine DETACHED_PROCESS (0x8) with CREATE_NO_WINDOW (0x08000000);
    # on Windows that combination prevents PowerShell from running the script.
    creation_flags = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    subprocess.Popen(
        [powershell_exe, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
         '-File', str(script_path)],
        cwd=tempfile.gettempdir(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creation_flags,
    )
    removed_shortcut = ''
    if details.get('shortcutPath'):
        sc = Path(str(details['shortcutPath']))
        if _shortcut_matches_spec(sc, launcher_command(install_dir)):
            try:
                sc.unlink()
                removed_shortcut = str(sc)
            except OSError:
                pass
    return {
        'ok': True,
        'installDir': str(install_dir),
        'removedShortcut': removed_shortcut,
        'removeData': bool(target_data_dir),
        'dataDir': target_data_dir,
    }
