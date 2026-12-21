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
import stat
import subprocess
import sys
import uuid
import webbrowser

from version import APP_NAME, APP_VERSION, RELEASE_ASSET_PREFIX, RELEASE_REPO, PYTHON_REQUIREMENT

SHORTCUT_NAME = f'{APP_NAME}.lnk'
ROOT = Path(__file__).resolve().parent
LOCAL_DIST_DIR = ROOT / 'dist'
_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def release_asset_name(version: str = APP_VERSION) -> str:
    return f'{RELEASE_ASSET_PREFIX}-{version}-win-x64.exe'


def portable_asset_name(version: str = APP_VERSION) -> str:
    return f'AgentBench-{version}-win-x64.zip'


def release_page_url() -> str:
    return f'https://github.com/{RELEASE_REPO}/releases/latest'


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
    icon = base / 'AgentBench.ico'
    if not _is_regular_file_no_reparse(icon):
        host_exe = base / 'host' / 'BenchWebViewHost.exe'
        icon = host_exe if _is_regular_file_no_reparse(host_exe) else target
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


def open_release_page(url: str | None = None) -> str:
    destination = url or release_page_url()
    try:
        opened = webbrowser.open(destination)
    except Exception as exc:
        raise OSError(f'无法调用系统浏览器：{exc}') from exc
    if not opened:
        raise OSError('系统浏览器未能打开安装包下载页。')
    return destination
