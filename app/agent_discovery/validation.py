"""File identity verification, PE metadata inspection, canonical deduplication, and runtime checks."""
from __future__ import annotations

import base64
import ctypes
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
from typing import Any, Callable
import urllib.parse


_INSTALLER_NAME_RE = re.compile(
    r'(?:^|[\s._-])(unins\d*|uninstall|uninstaller|setup|installer|update|updater|squirrel|crashpad|elevate|helper|redist)(?:[\s._-]|$)',
    re.IGNORECASE,
)

_INSTALLER_DESC_RE = re.compile(
    r'\b(installer|uninstaller|uninstall|setup\s+wizard|updater|squirrel)\b',
    re.IGNORECASE,
)

_GENERIC_HOST_EXES = frozenset({
    'electron.exe', 'python.exe', 'pythonw.exe', 'node.exe', 'java.exe',
    'javaw.exe', 'cmd.exe', 'powershell.exe', 'pwsh.exe', 'conhost.exe',
    'explorer.exe', 'svchost.exe', 'rundll32.exe', 'wscript.exe', 'cscript.exe',
    'bash.exe', 'sh.exe', 'git.exe', 'npm.exe', 'npx.exe', 'bun.exe', 'deno.exe',
})

_SUSPICIOUS_PATH_PARTS = frozenset({
    'downloads', 'recycle.bin', '$recycle.bin', 'temp', 'tmp',
    'cache', 'code cache', 'gpucache', 'backup', 'backups', 'old_backup',
})


@dataclass(frozen=True)
class PEVersionInfo:
    product_name: str = ''
    company_name: str = ''
    file_description: str = ''
    file_version: str = ''
    product_version: str = ''
    original_filename: str = ''
    is_pe: bool = False


def canonical_path_key(path: Path | str) -> str:
    """Canonical deduplication key resolving case, env vars, and NTFS junctions/symlinks."""
    raw = os.path.expandvars(str(path or '').strip().strip('"'))
    if not raw:
        return ''
    try:
        resolved = os.path.realpath(raw)
    except OSError:
        resolved = raw
    return os.path.normcase(os.path.normpath(resolved))


def expand_local_path(raw: str | Path, home: Path | None = None) -> Path:
    text = os.path.expandvars(str(raw or '').strip().strip('"'))
    base = home or Path.home()
    if text.startswith('~/') or text.startswith('~\\'):
        return base / text[2:]
    if text == '~':
        return base
    return Path(text)


def is_unc_path(path_str: str) -> bool:
    s = str(path_str or '').strip()
    return s.startswith('\\\\') or s.startswith('//')


def is_generic_host_exe(name: str) -> bool:
    return Path(str(name or '')).name.lower() in _GENERIC_HOST_EXES


def is_installer_or_uninstaller_name(path: Path | str) -> bool:
    stem = Path(str(path)).stem
    return bool(_INSTALLER_NAME_RE.search(stem))


def is_non_empty_file(path: Path) -> bool:
    try:
        st = path.stat()
        return path.is_file() and st.st_size > 0
    except OSError:
        return False


_VALID_PE_MACHINES = frozenset({0x014C, 0x8664, 0xAA64, 0x01C4, 0x0200})
_VALID_PE_OPT_MAGICS = frozenset({0x010B, 0x020B})
_IMAGE_FILE_EXECUTABLE_IMAGE = 0x0002
_IMAGE_FILE_DLL = 0x2000


def has_valid_pe_structure(path: Path, *, allow_dll: bool = False) -> bool:
    """Read-only structural validation of a Windows PE executable (DOS + PE + COFF + Optional header)."""
    try:
        st = path.stat()
        file_size = st.st_size
        if not path.is_file() or file_size < 96:
            return False
        with path.open('rb') as f:
            dos_hdr = f.read(64)
            if len(dos_hdr) < 64 or dos_hdr[:2] != b'MZ':
                return False
            e_lfanew = struct.unpack_from('<I', dos_hdr, 0x3C)[0]
            if e_lfanew < 64 or e_lfanew > 16 * 1024 * 1024 or e_lfanew + 26 > file_size:
                return False
            f.seek(e_lfanew)
            pe_hdr = f.read(26)
            if len(pe_hdr) < 26 or pe_hdr[:4] != b'PE\x00\x00':
                return False
            machine, _num_sections, _, _, _, size_opt_hdr, characteristics = struct.unpack_from('<HHIIIHH', pe_hdr, 4)
            if machine not in _VALID_PE_MACHINES:
                return False
            if not (characteristics & _IMAGE_FILE_EXECUTABLE_IMAGE):
                return False
            if not allow_dll and (characteristics & _IMAGE_FILE_DLL):
                return False
            if size_opt_hdr < 2 or e_lfanew + 24 + size_opt_hdr > file_size:
                return False
            opt_magic = struct.unpack_from('<H', pe_hdr, 24)[0]
            if opt_magic not in _VALID_PE_OPT_MAGICS:
                return False
            return True
    except OSError:
        return False


def has_pe_header(path: Path) -> bool:
    return has_valid_pe_structure(path)


@lru_cache(maxsize=512)
def _read_pe_version_info_cached(path_str: str, mtime_ns: int, size: int) -> PEVersionInfo:
    _ = (mtime_ns, size)
    p = Path(path_str)
    if not p.is_file() or size <= 0:
        return PEVersionInfo()
    is_pe = has_valid_pe_structure(p)
    if not is_pe or os.name != 'nt':
        return PEVersionInfo(is_pe=is_pe)
    try:
        version_dll = ctypes.windll.version
        dummy = ctypes.c_uint32(0)
        vsize = version_dll.GetFileVersionInfoSizeW(path_str, ctypes.byref(dummy))
        if not vsize:
            return PEVersionInfo(is_pe=True)
        buf = ctypes.create_string_buffer(vsize)
        if not version_dll.GetFileVersionInfoW(path_str, 0, vsize, buf):
            return PEVersionInfo(is_pe=True)

        # Query translation table for language/codepage pairs.
        ptr = ctypes.c_void_p()
        length = ctypes.c_uint32(0)
        langs: list[tuple[int, int]] = []
        if version_dll.VerQueryValueW(buf, r'\VarFileInfo\Translation', ctypes.byref(ptr), ctypes.byref(length)):
            if ptr.value and length.value >= 4:
                raw_trans = ctypes.string_at(ptr.value, length.value)
                for offset in range(0, len(raw_trans) - 3, 4):
                    lang, cp = struct.unpack_from('<HH', raw_trans, offset)
                    langs.append((lang, cp))
        for fallback in ((0x0409, 0x04B0), (0x0409, 0x04E4), (0x0000, 0x04B0), (0x0804, 0x04B0)):
            if fallback not in langs:
                langs.append(fallback)

        def _query_str(field_name: str) -> str:
            for lang, cp in langs:
                sub = f'\\StringFileInfo\\{lang:04x}{cp:04x}\\{field_name}'
                sptr = ctypes.c_void_p()
                slen = ctypes.c_uint32(0)
                if version_dll.VerQueryValueW(buf, sub, ctypes.byref(sptr), ctypes.byref(slen)):
                    if sptr.value and slen.value > 0:
                        val = ctypes.wstring_at(sptr.value).strip()
                        if val:
                            return val
            return ''

        file_ver = _query_str('FileVersion')
        prod_ver = _query_str('ProductVersion')
        # Fallback to VS_FIXEDFILEINFO if string version is empty.
        if not file_ver:
            fptr = ctypes.c_void_p()
            flen = ctypes.c_uint32(0)
            if version_dll.VerQueryValueW(buf, '\\', ctypes.byref(fptr), ctypes.byref(flen)):
                if fptr.value and flen.value >= 16:
                    raw_fixed = ctypes.string_at(fptr.value, 24)
                    _, _, ms, ls = struct.unpack_from('<IIII', raw_fixed, 0)
                    file_ver = f'{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}'

        return PEVersionInfo(
            product_name=_query_str('ProductName'),
            company_name=_query_str('CompanyName'),
            file_description=_query_str('FileDescription'),
            file_version=file_ver,
            product_version=prod_ver,
            original_filename=_query_str('OriginalFilename'),
            is_pe=True,
        )
    except Exception:
        return PEVersionInfo(is_pe=is_pe)


def read_pe_version_info(path: Path | str) -> PEVersionInfo:
    p = Path(path)
    try:
        st = p.stat()
        if not p.is_file() or st.st_size <= 0:
            return PEVersionInfo()
        return _read_pe_version_info_cached(str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return PEVersionInfo()


def verify_desktop_identity(
    path: Path,
    *,
    expected_exes: tuple[str, ...],
    product_keywords: tuple[str, ...] = (),
    publishers: tuple[str, ...] = (),
    exclude_keywords: tuple[str, ...] = (),
    pe_reader: Callable[[Path], PEVersionInfo] = read_pe_version_info,
    allow_unverified_stub: bool = False,
) -> tuple[bool, str, PEVersionInfo]:
    """Validate that a candidate desktop executable belongs to the target Agent.

    Returns (accepted, confidence, pe_info) where confidence is 'high' | 'medium' | 'low'.
    Rejects:
      - missing or 0-byte files
      - non-PE files disguised with .exe extension
      - installers / uninstallers / updaters
      - generic host executables (electron.exe, node.exe, python.exe, etc.)
      - PE binaries whose ProductName / CompanyName / FileDescription contradict the product
    """
    if not is_non_empty_file(path):
        return False, 'low', PEVersionInfo()
    if is_generic_host_exe(path.name):
        return False, 'low', PEVersionInfo()
    if is_installer_or_uninstaller_name(path):
        return False, 'low', PEVersionInfo()
    if path.suffix.lower() not in ('.exe', ''):
        return False, 'low', PEVersionInfo()

    info = pe_reader(path)
    if not info.is_pe and not allow_unverified_stub:
        return False, 'low', info

    meta_blob = ' '.join(
        x for x in (info.product_name, info.company_name, info.file_description, info.original_filename) if x
    ).lower()

    if meta_blob and _INSTALLER_DESC_RE.search(meta_blob):
        return False, 'low', info

    if exclude_keywords and meta_blob:
        for bad in exclude_keywords:
            if bad.lower() in meta_blob:
                return False, 'low', info

    exe_match = (not expected_exes) or (path.name.lower() in {e.lower() for e in expected_exes})
    kw_list = tuple(k.lower() for k in (*product_keywords, *publishers) if k)

    if meta_blob:
        if kw_list:
            if any(k in meta_blob for k in kw_list):
                return True, 'high', info
            # Real PE binary has explicit non-empty ProductName/CompanyName that does NOT match any keyword!
            # Reject to eliminate same-name false positives (e.g. an unrelated app named Cursor.exe or Devin.exe).
            if info.product_name or info.company_name:
                return False, 'low', info
        return (True, 'high' if exe_match else 'medium', info)

    # Valid PE binary without embedded version metadata (e.g., stripped binary).
    if not exe_match:
        return False, 'low', info
    if not info.is_pe:
        return False, 'low', info
    return True, 'medium', info


_RUNTIME_HELPER_EXES = frozenset({
    'node.exe', 'python.exe', 'pythonw.exe', 'pwsh.exe', 'powershell.exe',
    'cmd.exe', 'conhost.exe', 'where.exe', 'findstr.exe', 'taskkill.exe',
    'bun.exe', 'deno.exe', 'sh.exe', 'bash.exe', 'git.exe',
})

_BATCH_HEADER_ONLY_COMMANDS = frozenset({
    'echo', 'set', 'setlocal', 'endlocal', 'goto', 'exit', 'shift',
    'pushd', 'popd', 'cd', 'chdir', 'title', 'chcp', 'cls', 'verify',
    'pause', 'prompt', 'path', 'color', 'mode',
    'for', 'copy', 'xcopy', 'robocopy', 'move', 'ren', 'rename',
    'del', 'erase', 'mkdir', 'md', 'rmdir', 'rd', 'attrib', 'type',
    'find', 'findstr', 'timeout', 'choice', 'where', 'reg', 'icacls',
    'ver', 'vol', 'assoc', 'ftype',
})

_BATCH_RUNTIME_COMMANDS = {
    'node': 'Node.js',
    'node.exe': 'Node.js',
    'python': 'Python',
    'python3': 'Python',
    'python.exe': 'Python',
    'py': 'Python',
    'py.exe': 'Python',
    'pwsh': 'PowerShell',
    'pwsh.exe': 'PowerShell',
    'powershell': 'PowerShell',
    'powershell.exe': 'PowerShell',
    'bun': 'Bun',
    'bun.exe': 'Bun',
    'deno': 'Deno',
    'deno.exe': 'Deno',
}

_BATCH_KNOWN_LAUNCHERS = frozenset({
    'node', 'node.exe', 'python', 'python3', 'python.exe', 'py', 'py.exe',
    'pwsh', 'pwsh.exe', 'powershell', 'powershell.exe', 'cmd', 'cmd.exe',
    'bun', 'bun.exe', 'deno', 'deno.exe', 'npx', 'npm', 'pnpm', 'yarn',
    'uv', 'uvx', 'wsl', 'bash', 'sh', 'git', 'cargo', 'go', 'java', 'dotnet',
    'exec',
})

_GENERIC_ENTRY_STEMS = frozenset({
    'cli', 'index', 'main', 'bin', 'run', 'app', 'start', 'entry', 'dist', 'bundle', 'loader', 'wrapper',
    'helper', 'shim', 'launch', 'launcher', 'exec',
})

# Matches both extensioned AND extensionless %~dp0 / %dp0% targets (e.g. %dp0%\node_modules\cline\bin\cline)
_DP0_QUOTED_TARGET_RE = re.compile(
    r'"%(?:~dp0|dp0%)[\\/]*([^"\r\n]+?)"',
    re.IGNORECASE,
)
_DP0_UNQUOTED_TARGET_RE = re.compile(
    r'(?<!")%(?:~dp0|dp0%)[\\/]*([^\s"\'&|<>()]+)',
    re.IGNORECASE,
)
_PS1_BASEDIR_TARGET_RE = re.compile(
    r'["\']?\$basedir[\\/]([^"\'\r\n\s&|<>()]+)["\']?',
    re.IGNORECASE,
)
_NODE_MODULES_PKG_RE = re.compile(
    r'node_modules[\\/]((?:@[^\\/\s"\']+[\\/])?[^\\/\s"\']+)',
    re.IGNORECASE,
)
_EXPLICIT_FILE_TARGET_RE = re.compile(
    r'(?:"([^"\r\n]+?\.(?:exe|cmd|bat|ps1|js|cjs|mjs|py))"|'
    r'(?:^|\s)((?:[A-Za-z]:[\\/]|\.\.?[\\/])[^\s"\'&|<>()]+?\.(?:exe|cmd|bat|ps1|js|cjs|mjs|py))(?=$|\s))',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CliScriptInspection:
    is_valid_script: bool
    entry_type: str
    resolved_target: str = ''
    target_rel: str = ''
    target_exists: bool = True
    runtime_required: str = ''
    runtime_available: bool = True
    package_hints: tuple[str, ...] = ()
    reason: str = ''
    delegated_paths: tuple[str, ...] = ()
    delegated_commands: tuple[str, ...] = ()
    has_delegation: bool = False
    identity_targets: tuple[str, ...] = ()


def _extract_package_hints_from_path(target_path: Path | str, script_text: str = '') -> tuple[str, ...]:
    hints: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        v = str(val or '').strip().lower()
        if v and v not in seen:
            seen.add(v)
            hints.append(v)

    text_sources = [str(target_path or ''), script_text or '']
    for src in text_sources:
        for m in _NODE_MODULES_PKG_RE.finditer(src):
            pkg = m.group(1).replace('\\', '/').strip('/')
            _add(pkg)
            if '/' in pkg:
                _add(pkg.split('/', 1)[1])

    # Read nearby package.json (read-only, up to 4 parent levels inside node_modules)
    try:
        p = Path(target_path) if target_path else None
        if p and p.is_file():
            cur = p.parent
            for _ in range(4):
                pj = cur / 'package.json'
                if pj.is_file():
                    try:
                        import json
                        raw = json.loads(pj.read_text('utf-8-sig', errors='ignore')[:32768])
                        if isinstance(raw, dict):
                            name = str(raw.get('name') or '').strip()
                            if name:
                                _add(name)
                                if '/' in name:
                                    _add(name.split('/', 1)[1])
                            bin_field = raw.get('bin')
                            if isinstance(bin_field, dict):
                                for bk in bin_field.keys():
                                    _add(str(bk))
                    except Exception:
                        pass
                    break
                if cur.name.lower() == 'node_modules' or cur.parent == cur:
                    break
                cur = cur.parent
    except OSError:
        pass
    return tuple(hints)


def _line_is_if_exist_probe(line: str) -> bool:
    return bool(re.match(r'^\s*@?if\s+(?:not\s+)?exist\b', line, re.IGNORECASE))


def _split_batch_subcommands(line: str) -> list[str]:
    """Split a batch line on unquoted &, &&, || into individual subcommands."""
    parts: list[str] = []
    buf: list[str] = []
    in_quote = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == '"':
            in_quote = not in_quote
            buf.append(ch)
            i += 1
            continue
        if not in_quote and ch in ('&', '|'):
            seg = ''.join(buf).strip()
            if seg:
                parts.append(seg)
            buf = []
            if i + 1 < n and line[i + 1] == ch:
                i += 2
            else:
                i += 1
            continue
        buf.append(ch)
        i += 1
    seg = ''.join(buf).strip()
    if seg:
        parts.append(seg)
    return parts


def _first_batch_token(stmt: str) -> tuple[str, str]:
    """Return (first_token_unquoted, remainder) for a batch statement."""
    s = stmt.lstrip()
    while s.startswith('@'):
        s = s[1:].lstrip()
    if not s:
        return '', ''
    if s.startswith('"'):
        end = s.find('"', 1)
        if end > 1:
            return s[1:end], s[end + 1:].strip()
        return s.strip('"'), ''
    m = re.match(r'^([^\s\t(]+)(.*)$', s)
    if not m:
        return s, ''
    return m.group(1), m.group(2).strip()


def _detect_runtime_from_var_assignments(text: str) -> dict[str, str]:
    """Detect batch variables bound to known runtimes (e.g. SET _prog=%dp0%\\node.exe / SET _prog=node)."""
    var_runtimes: dict[str, str] = {}
    for raw_line in text.splitlines():
        for sub in _split_batch_subcommands(raw_line):
            tok, rest = _first_batch_token(sub)
            if tok.lower() != 'set' or not rest:
                continue
            r = rest.strip()
            if r.lower().startswith('/a ') or r.lower().startswith('/p '):
                continue
            if r.startswith('"') and r.endswith('"') and len(r) >= 2:
                r = r[1:-1]
            if '=' not in r:
                continue
            var_name, var_val = r.split('=', 1)
            var_name = var_name.strip().lower()
            var_val_low = var_val.strip().strip('"').lower()
            if not var_name:
                continue
            base = Path(var_val_low.replace('%dp0%', '').replace('%~dp0', '').lstrip('\\/')).name
            if base in _BATCH_RUNTIME_COMMANDS:
                var_runtimes[var_name] = _BATCH_RUNTIME_COMMANDS[base]
            elif var_val_low in _BATCH_RUNTIME_COMMANDS:
                var_runtimes[var_name] = _BATCH_RUNTIME_COMMANDS[var_val_low]
    return var_runtimes


def _infer_shebang_runtime(raw: bytes) -> str:
    if not raw.startswith(b'#!'):
        return ''
    first_line = raw.splitlines()[0].decode('utf-8', errors='ignore').lower()
    if 'node' in first_line:
        return 'Node.js'
    if 'python' in first_line:
        return 'Python'
    if 'pwsh' in first_line or 'powershell' in first_line:
        return 'PowerShell'
    if 'bun' in first_line:
        return 'Bun'
    if 'deno' in first_line:
        return 'Deno'
    if 'bash' in first_line or '/sh' in first_line or ' sh' in first_line:
        return 'Shell'
    return ''


def _check_runtime_available(runtime: str, script_dir: Path, target_dir: Path | None, which_fn: Callable[[str], str | None]) -> bool:
    if not runtime:
        return True
    rt = runtime.lower()
    if rt.startswith('node'):
        local_hits = [(script_dir / 'node.exe').is_file()]
        if target_dir is not None:
            local_hits.append((target_dir / 'node.exe').is_file())
        return bool(any(local_hits) or which_fn('node') or which_fn('node.exe'))
    if rt.startswith('python'):
        return bool(which_fn('python') or which_fn('python3') or which_fn('python.exe'))
    if rt.startswith('powershell'):
        return bool(which_fn('pwsh') or which_fn('powershell') or which_fn('powershell.exe'))
    if rt == 'bun':
        return bool(which_fn('bun') or which_fn('bun.exe'))
    if rt == 'deno':
        return bool(which_fn('deno') or which_fn('deno.exe'))
    return True


_BATCH_VAR_REF_RE = re.compile(r'%([A-Za-z_][A-Za-z0-9_]*)%')


def _expand_batch_vars(raw: str, script_dir: Path, local_vars: dict[str, str]) -> str:
    """Statically expand %~dp0, %dp0%, known local SET variables, and OS env vars (bounded, read-only)."""
    dp0_val = str(script_dir).rstrip('\\/') + '\\'
    val = re.sub(r'%~dp0|%dp0%', lambda _m: dp0_val, raw, flags=re.IGNORECASE)
    for _ in range(4):
        changed = False

        def _repl(m: re.Match[str]) -> str:
            nonlocal changed
            key = m.group(1).lower()
            if key in local_vars:
                changed = True
                return local_vars[key]
            return m.group(0)

        nxt = _BATCH_VAR_REF_RE.sub(_repl, val)
        val = nxt
        if not changed:
            break
    val = os.path.expandvars(val)
    # Collapse redundant backslashes except leading UNC prefix
    if val.startswith('\\\\'):
        val = '\\\\' + re.sub(r'\\{2,}', r'\\', val[2:])
    else:
        val = re.sub(r'\\{2,}', r'\\', val)
    return val


def _has_unexpanded_batch_var(text: str) -> bool:
    return bool(_BATCH_VAR_REF_RE.search(text)) or ('%%' in text)


def _has_wildcard_pattern(text: str) -> bool:
    return ('*' in text) or ('?' in text) or ('%%' in text)


def _analyze_batch_script(path: Path, text: str) -> dict[str, Any]:
    """Structurally parse a Windows .cmd/.bat script to separate headers/probes/loops from real launch actions."""
    var_runtimes = _detect_runtime_from_var_assignments(text)
    local_vars: dict[str, str] = {'dp0': str(path.parent).rstrip('\\/') + '\\'}
    rel_targets: list[tuple[str, str]] = []  # unconditional (rel_path, inferred_runtime)
    seen_rels: set[str] = set()
    optional_rel_targets: list[tuple[str, str]] = []  # conditional if-exist (rel_path, inferred_runtime)
    seen_opt_rels: set[str] = set()
    explicit_targets: list[tuple[Path, str]] = []  # unconditional (resolved_path, inferred_runtime)
    seen_explicit: set[str] = set()
    optional_explicit_targets: list[tuple[Path, str]] = []
    seen_opt_explicit: set[str] = set()
    compound_launches: list[dict[str, Any]] = []  # compound runtime + required args / archives
    unresolved_dynamic_targets: list[str] = []
    delegated_commands: list[str] = []
    has_launch_action = False
    inferred_wrapper_runtime = ''

    def _runtime_for_head(head_tok: str) -> str:
        low = head_tok.strip().strip('"').lower()
        if not low:
            return ''
        if low.startswith('%') and low.endswith('%') and len(low) > 2:
            rt = var_runtimes.get(low[1:-1], '')
            if rt:
                return rt
            exp_low = _expand_batch_vars(low, path.parent, local_vars).lower()
            base_exp = Path(exp_low).name
            if base_exp in _BATCH_RUNTIME_COMMANDS:
                return _BATCH_RUNTIME_COMMANDS[base_exp]
            return ''
        if low in _BATCH_RUNTIME_COMMANDS:
            return _BATCH_RUNTIME_COMMANDS[low]
        exp_low = _expand_batch_vars(low, path.parent, local_vars).lower()
        base = Path(exp_low.replace('%dp0%', '').replace('%~dp0', '').lstrip('\\/')).name
        if base in _BATCH_RUNTIME_COMMANDS:
            return _BATCH_RUNTIME_COMMANDS[base]
        return ''

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if low.startswith('rem ') or low == 'rem' or stripped.startswith('::') or stripped.startswith(':'):
            continue
        if stripped in ('(', ')', ') else (', ') else'):
            continue
        if re.match(r'^\)\s*else\b', low):
            stripped = re.sub(r'^\)\s*else\s*\(?\s*', '', stripped, flags=re.IGNORECASE).strip()
            if not stripped:
                continue

        is_if_probe = _line_is_if_exist_probe(stripped)
        if is_if_probe:
            # Strip "IF [NOT] EXIST <cond>" prefix; keep only inline body if present
            m_if = re.match(r'^@?if\s+(?:not\s+)?exist\s+(?:"[^"]*"|\S+)\s*(.*)$', stripped, re.IGNORECASE)
            body = m_if.group(1).strip() if m_if else ''
            if body.startswith('('):
                body = body[1:].strip()
            if body.endswith(')'):
                body = body[:-1].strip()
            if not body:
                continue
            stripped = body

        for sub in _split_batch_subcommands(stripped):
            stmt = sub.strip()
            if not stmt or stmt in ('(', ')'):
                continue
            if stmt.startswith('('):
                stmt = stmt[1:].strip()
            if stmt.endswith(')'):
                stmt = stmt[:-1].strip()
            if not stmt:
                continue
            tok, rest = _first_batch_token(stmt)
            tok_low = tok.lower()
            if not tok_low or tok_low in ('rem', 'else', 'if'):
                continue
            if tok_low == 'set':
                # Track static SET variable assignments (ignore /a arithmetic and /p interactive prompt)
                r = rest.strip()
                if r and not r.lower().startswith('/a ') and not r.lower().startswith('/p '):
                    if r.startswith('"') and r.endswith('"') and len(r) >= 2:
                        r = r[1:-1]
                    if '=' in r:
                        vname, vval = r.split('=', 1)
                        vname = vname.strip().lower()
                        vval_clean = vval.strip().strip('"')
                        if vname and not _has_wildcard_pattern(vval_clean):
                            expanded_v = _expand_batch_vars(vval_clean, path.parent, local_vars)
                            local_vars[vname] = expanded_v
                continue
            if tok_low in _BATCH_HEADER_ONLY_COMMANDS:
                continue
            if tok_low == 'call':
                if not rest or rest.startswith(':'):
                    continue
                stmt = rest
                tok, rest = _first_batch_token(stmt)
                tok_low = tok.lower()
                if not tok_low or tok_low in _BATCH_HEADER_ONLY_COMMANDS:
                    continue
            elif tok_low == 'start':
                # Strip common start switches (/b, /wait, /min, empty title "")
                rem = rest
                while rem:
                    t2, r2 = _first_batch_token(rem)
                    if t2.startswith('/') or rem.startswith('""'):
                        rem = r2
                        continue
                    break
                if not rem:
                    continue
                stmt = rem
                tok, rest = _first_batch_token(stmt)
                tok_low = tok.lower()
                if not tok_low or tok_low in _BATCH_HEADER_ONLY_COMMANDS:
                    continue

            head_rt = _runtime_for_head(tok)
            if head_rt and not inferred_wrapper_runtime:
                inferred_wrapper_runtime = head_rt

            # 1) Check %dp0% / %~dp0 targets on this launch statement (both extensioned & extensionless)
            stmt_found_dp0 = False
            for pattern in (_DP0_QUOTED_TARGET_RE, _DP0_UNQUOTED_TARGET_RE):
                for m in pattern.finditer(stmt):
                    rel = m.group(1).replace('/', '\\').lstrip('\\').rstrip('\\')
                    if not rel or _has_wildcard_pattern(rel):
                        continue
                    base_name = Path(rel).name.lower()
                    if not base_name or base_name in ('.', '..'):
                        continue
                    if base_name in _RUNTIME_HELPER_EXES and 'node_modules' not in rel.lower():
                        if base_name in _BATCH_RUNTIME_COMMANDS and not head_rt:
                            head_rt = _BATCH_RUNTIME_COMMANDS[base_name]
                        continue
                    key = rel.lower()
                    if is_if_probe:
                        if key not in seen_opt_rels:
                            seen_opt_rels.add(key)
                            optional_rel_targets.append((rel, head_rt))
                    else:
                        if key not in seen_rels:
                            seen_rels.add(key)
                            rel_targets.append((rel, head_rt))
                    stmt_found_dp0 = True
                    has_launch_action = True

            if stmt_found_dp0:
                continue

            # 2) Expand statically known SET variables on this statement and check explicit file targets
            stmt_expanded = _expand_batch_vars(stmt, path.parent, local_vars)
            tok_expanded = _expand_batch_vars(tok, path.parent, local_vars).strip().strip('"')
            head_exe_path: Path | None = None
            if (
                tok_expanded.lower().endswith('.exe')
                and not _has_wildcard_pattern(tok_expanded)
                and not _has_unexpanded_batch_var(tok_expanded)
                and Path(tok_expanded).name.lower() not in _RUNTIME_HELPER_EXES
            ):
                cand_h = Path(tok_expanded)
                head_exe_path = cand_h if cand_h.is_absolute() else (path.parent / cand_h)

            stmt_script_paths: list[Path] = []
            stmt_unresolved: list[str] = []
            stmt_found_explicit = False
            stmt_has_direct_asar = False
            for m in _EXPLICIT_FILE_TARGET_RE.finditer(stmt_expanded):
                raw_target = (m.group(1) or m.group(2) or '').strip()
                if not raw_target or _has_wildcard_pattern(raw_target):
                    continue
                if _has_unexpanded_batch_var(raw_target):
                    unresolved_dynamic_targets.append(raw_target)
                    stmt_unresolved.append(raw_target)
                    continue
                if _ASAR_MEMBER_RE.search(raw_target):
                    stmt_has_direct_asar = True
                    has_launch_action = True
                    continue
                base_name = Path(raw_target).name.lower()
                if base_name in _RUNTIME_HELPER_EXES and 'node_modules' not in raw_target.lower():
                    if base_name in _BATCH_RUNTIME_COMMANDS and not head_rt:
                        head_rt = _BATCH_RUNTIME_COMMANDS[base_name]
                    continue
                cand = Path(raw_target)
                if not cand.is_absolute():
                    cand = path.parent / cand
                ekey = os.path.normcase(os.path.normpath(str(cand)))
                if head_exe_path is not None and ekey == os.path.normcase(os.path.normpath(str(head_exe_path))):
                    continue
                if cand.suffix.lower() in ('.js', '.cjs', '.mjs', '.ps1', '.py'):
                    stmt_script_paths.append(cand)
                if is_if_probe:
                    if ekey not in seen_opt_explicit:
                        seen_opt_explicit.add(ekey)
                        optional_explicit_targets.append((cand, head_rt))
                else:
                    if ekey not in seen_explicit:
                        seen_explicit.add(ekey)
                        explicit_targets.append((cand, head_rt))
                stmt_found_explicit = True
                has_launch_action = True

            # Extract explicit --require / -r arguments (including ones without standard script suffix or with unresolved/cyclic vars)
            stmt_require_re = re.compile(r'(?:^|\s)(?:--require|-r)(?:=|\s+)(?:"([^"]+)"|(\S+))', re.IGNORECASE)
            if not is_if_probe and head_exe_path is not None:
                seen_req_keys = {os.path.normcase(os.path.normpath(str(p))) for p in stmt_script_paths}
                for rm in stmt_require_re.finditer(stmt_expanded):
                    req_raw = (rm.group(1) or rm.group(2) or '').strip()
                    if not req_raw:
                        continue
                    if _has_unexpanded_batch_var(req_raw):
                        if req_raw not in stmt_unresolved:
                            stmt_unresolved.append(req_raw)
                        if req_raw not in unresolved_dynamic_targets:
                            unresolved_dynamic_targets.append(req_raw)
                        continue
                    cand_r = Path(req_raw)
                    if not cand_r.is_absolute():
                        cand_r = path.parent / cand_r
                    rkey = os.path.normcase(os.path.normpath(str(cand_r)))
                    if rkey not in seen_req_keys:
                        seen_req_keys.add(rkey)
                        stmt_script_paths.append(cand_r)

            # Compound launch: custom runtime .exe host + required script arguments (e.g. --require) or direct ASAR entry
            if not is_if_probe and head_exe_path is not None and (stmt_script_paths or stmt_unresolved or stmt_has_direct_asar):
                stmt_without_requires = stmt_require_re.sub(' ', stmt_expanded)
                non_require_scripts: list[Path] = []
                for m2 in _EXPLICIT_FILE_TARGET_RE.finditer(stmt_without_requires):
                    rt2 = (m2.group(1) or m2.group(2) or '').strip()
                    if not rt2 or _has_wildcard_pattern(rt2) or _has_unexpanded_batch_var(rt2) or _ASAR_MEMBER_RE.search(rt2):
                        continue
                    c2 = Path(rt2)
                    if not c2.is_absolute():
                        c2 = path.parent / c2
                    if c2.suffix.lower() in ('.js', '.cjs', '.mjs', '.ps1', '.py'):
                        non_require_scripts.append(c2)
                archive_targets, archive_member_targets, unresolved_archives = _extract_linked_asar_targets(
                    stmt_without_requires,
                    path.parent,
                    local_vars,
                )
                compound_launches.append({
                    'host_exe': head_exe_path,
                    'req_scripts': stmt_script_paths,
                    'non_require_scripts': non_require_scripts,
                    'unresolved_targets': stmt_unresolved,
                    'archive_targets': archive_targets,
                    'archive_member_targets': archive_member_targets,
                    'unresolved_archives': unresolved_archives,
                    'has_only_preload_requires': not bool(non_require_scripts),
                })
                has_launch_action = True
                continue

            if not is_if_probe and head_exe_path is not None and not stmt_found_explicit:
                ekey = os.path.normcase(os.path.normpath(str(head_exe_path)))
                if ekey not in seen_explicit:
                    seen_explicit.add(ekey)
                    explicit_targets.append((head_exe_path, head_rt))
                stmt_found_explicit = True
                has_launch_action = True

            if stmt_found_explicit:
                continue

            # 3) Check direct external command / runtime invocation
            if head_rt:
                # Runtime invocation without a matched path needs at least a non-empty argument
                if rest and rest.strip() not in ('%*', '%1'):
                    has_launch_action = True
                    arg_tok, _ = _first_batch_token(rest)
                    if arg_tok and not arg_tok.startswith(('-', '%')):
                        delegated_commands.append(Path(arg_tok).stem.lower())
                continue

            if tok_low in _BATCH_KNOWN_LAUNCHERS:
                if rest:
                    has_launch_action = True
                    arg_tok, _ = _first_batch_token(rest)
                    if arg_tok and not arg_tok.startswith(('-', '%')):
                        delegated_commands.append(Path(arg_tok).stem.lower())
                continue

            # Plain external command invocation (e.g., `cline %*` or `mytool --flag`)
            # Reject stray prose words unless followed by batch args or looking like an executable/command token
            if re.fullmatch(r'[A-Za-z0-9._\\/:@-]+', tok) and (
                any(arg in rest for arg in ('%*', '%1', '%~', '--', '-'))
                or tok_low.endswith(('.exe', '.cmd', '.bat', '.ps1', '.com'))
            ):
                has_launch_action = True
                cmd_stem = Path(tok).stem.lower()
                if cmd_stem and cmd_stem not in delegated_commands:
                    delegated_commands.append(cmd_stem)

    return {
        'rel_targets': rel_targets,
        'optional_rel_targets': optional_rel_targets,
        'explicit_targets': explicit_targets,
        'optional_explicit_targets': optional_explicit_targets,
        'compound_launches': compound_launches,
        'unresolved_dynamic_targets': unresolved_dynamic_targets,
        'delegated_commands': tuple(delegated_commands),
        'has_launch_action': has_launch_action,
        'inferred_runtime': inferred_wrapper_runtime,
    }


_MAX_ASAR_HEADER_BYTES = 16 * 1024 * 1024
_MAX_ASAR_PATH_DEPTH = 32
_MAX_ASAR_CONTENT_SAMPLE = 65536
_MAX_EVAL_STATIC_BYTES = 32768

_ASAR_MEMBER_RE = re.compile(
    r'([A-Za-z]:[\\/][^"\'\r\n]*?\.asar|[^"\'\s\r\n]*?\.asar)[\\/]([^"\'\r\n]+)',
    re.IGNORECASE,
)
_ASAR_MEMBER_TOKEN_RE = re.compile(
    r'"([A-Za-z]:[\\/][^"\r\n]*?\.asar|[^"\r\n]*?\.asar)[\\/]([^"\r\n]+)"'
    r"|'([A-Za-z]:[\\/][^'\r\n]*?\.asar|[^'\r\n]*?\.asar)[\\/]([^'\r\n]+)'"
    r'|([A-Za-z]:[\\/][^\s"\'\r\n]*?\.asar|[^\s"\'\r\n]*?\.asar)[\\/]([^\s"\'\r\n]+)',
    re.IGNORECASE,
)
_ASAR_ONLY_RE = re.compile(
    r'([A-Za-z]:[\\/][^"\'\r\n]*?\.asar|[^"\'\s\r\n]*?\.asar)(?=$|["\'\s])',
    re.IGNORECASE,
)
_EVAL_ARG_RE = re.compile(
    r'(?:^|\s)(?:--eval|-e)(?:=|\s+)(?:"([^"]+)"|\'([^\']+)\'|(\S+))|"(?:--eval|-e)=([^"]+)"',
    re.IGNORECASE,
)
_DATA_JS_B64_RE = re.compile(
    r'data:(?:text|application)/javascript(?:;[^,\'"\s)]*)?;base64,([A-Za-z0-9+/=_-]{1,32768})',
    re.IGNORECASE,
)
_DATA_JS_PLAIN_RE = re.compile(
    r'data:(?:text|application)/javascript,([^\'"\)]{1,16384})',
    re.IGNORECASE,
)
_EVAL_LOADER_VERB_RE = re.compile(
    r'\b(?:import|require|createRequire|pathToFileURL|fileURLToPath|_load|runMain)\b',
)
_EVAL_ENV_DOT_RE = re.compile(r'\bprocess\.env(?:\?\.|\.)([A-Za-z_][A-Za-z0-9_]*)\b')
_EVAL_ENV_BRACKET_RE = re.compile(r'\bprocess\.env\s*\[\s*[\'"`]([A-Za-z_][A-Za-z0-9_]*)[\'"`]\s*\]')
_EVAL_ENV_DESTRUCT_RE = re.compile(r'\b(?:const|let|var)\s*\{\s*([^}]{1,256})\}\s*=\s*process\.env\b')
_EVAL_ENV_ALIAS_RE = re.compile(r'\b(?:const|let|var)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*process\.env\b')
_STATIC_JS_REL_LITERAL_RE = re.compile(
    r'[\'"`]((?:node_modules[\\/])?[A-Za-z0-9@._/\\-]+\.(?:js|cjs|mjs))[\'"`]',
    re.IGNORECASE,
)


def _extract_linked_asar_targets(
    stmt_without_requires: str,
    script_dir: Path,
    local_vars: dict[str, str],
) -> tuple[list[Path], list[tuple[Path, str]], list[str]]:
    """Statically link ONLY ASAR archive/member targets actually referenced by the launch statement or its --eval loader."""
    archive_targets: list[Path] = []
    archive_member_targets: list[tuple[Path, str]] = []
    seen_arch: set[str] = set()
    seen_arch_member: set[tuple[str, str]] = set()
    unresolved_archives: list[str] = []

    def _record_member(araw: str, mraw: str) -> None:
        a = araw.strip().strip('"\'')
        m = mraw.strip().strip('"\'').replace('\\', '/').strip('/')
        if not a or not m or _has_wildcard_pattern(a) or _has_wildcard_pattern(m):
            return
        if _has_unexpanded_batch_var(a) or _has_unexpanded_batch_var(m):
            full_raw = f'{a}/{m}'
            if full_raw not in unresolved_archives:
                unresolved_archives.append(full_raw)
            return
        acand = Path(a)
        if not acand.is_absolute():
            acand = script_dir / acand
        akey = os.path.normcase(os.path.normpath(str(acand)))
        mkey = (akey, m.lower())
        if mkey not in seen_arch_member:
            seen_arch_member.add(mkey)
            archive_member_targets.append((acand, m))
        if akey not in seen_arch:
            seen_arch.add(akey)
            archive_targets.append(acand)

    def _scan_direct_blob(blob: str) -> None:
        for mm in _ASAR_MEMBER_TOKEN_RE.finditer(blob):
            araw = mm.group(1) or mm.group(3) or mm.group(5) or ''
            mraw = mm.group(2) or mm.group(4) or mm.group(6) or ''
            _record_member(araw, mraw)

    # 1) Direct .asar\member arguments present on the launch statement itself
    _scan_direct_blob(stmt_without_requires)

    # 2) Static inspection of --eval / -e inline bootstrapper (pure read-only decode, zero execution)
    eval_blobs: list[str] = []
    for em in _EVAL_ARG_RE.finditer(stmt_without_requires):
        raw_ev = (em.group(1) or em.group(2) or em.group(3) or em.group(4) or '').strip()
        if not raw_ev:
            continue
        raw_ev = raw_ev[:_MAX_EVAL_STATIC_BYTES]
        eval_blobs.append(raw_ev)
        for bm in _DATA_JS_B64_RE.finditer(raw_ev):
            b64_raw = bm.group(1).strip()
            pad = (-len(b64_raw)) % 4
            try:
                decoded = base64.b64decode(b64_raw + ('=' * pad), altchars=b'-_' if ('-' in b64_raw or '_' in b64_raw) else None)
                if len(decoded) <= _MAX_EVAL_STATIC_BYTES:
                    eval_blobs.append(decoded.decode('utf-8', errors='ignore'))
            except Exception:
                pass
        for pm in _DATA_JS_PLAIN_RE.finditer(raw_ev):
            try:
                unquoted = urllib.parse.unquote(pm.group(1))[:_MAX_EVAL_STATIC_BYTES]
                if unquoted:
                    eval_blobs.append(unquoted)
            except Exception:
                pass

    for blob in eval_blobs:
        if not _EVAL_LOADER_VERB_RE.search(blob):
            continue
        # Direct literal .asar/member path inside eval code
        _scan_direct_blob(blob)
        # Environment variables explicitly referenced by eval code
        ref_vars: list[str] = []
        for vm in _EVAL_ENV_DOT_RE.finditer(blob):
            vn = vm.group(1).lower()
            if vn not in ref_vars:
                ref_vars.append(vn)
        for vm in _EVAL_ENV_BRACKET_RE.finditer(blob):
            vn = vm.group(1).lower()
            if vn not in ref_vars:
                ref_vars.append(vn)
        for dm in _EVAL_ENV_DESTRUCT_RE.finditer(blob):
            for part in dm.group(1).split(','):
                name_tok = part.split(':', 1)[0].split('=', 1)[0].strip()
                if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name_tok):
                    vn = name_tok.lower()
                    if vn not in ref_vars:
                        ref_vars.append(vn)
        for am in _EVAL_ENV_ALIAS_RE.finditer(blob):
            alias = re.escape(am.group(1))
            for vm in re.finditer(rf'\b{alias}(?:\?\.|\.)([A-Za-z_][A-Za-z0-9_]*)\b', blob):
                vn = vm.group(1).lower()
                if vn not in ref_vars:
                    ref_vars.append(vn)
            for vm in re.finditer(rf'\b{alias}\s*\[\s*[\'"`]([A-Za-z_][A-Za-z0-9_]*)[\'"`]\s*\]', blob):
                vn = vm.group(1).lower()
                if vn not in ref_vars:
                    ref_vars.append(vn)

        # Resolve ONLY those referenced env vars against the script's static SET bindings
        for vn in ref_vars:
            if vn not in local_vars:
                continue
            val = _expand_batch_vars(local_vars[vn], script_dir, local_vars)
            if _has_unexpanded_batch_var(val) and ('.asar' in val.lower() or any(ext in val.lower() for ext in ('.js', '.cjs', '.mjs'))):
                if val not in unresolved_archives:
                    unresolved_archives.append(val)
                continue
            matched_member = False
            for mm in _ASAR_MEMBER_RE.finditer(val):
                _record_member(mm.group(1) or '', mm.group(2) or '')
                matched_member = True
            if not matched_member:
                # If referenced var points to the .asar archive itself, check if eval statically joins a JS entry path
                am_only = _ASAR_ONLY_RE.search(val)
                if am_only:
                    araw = am_only.group(1)
                    for lit in _STATIC_JS_REL_LITERAL_RE.finditer(blob):
                        _record_member(araw, lit.group(1))

    return archive_targets, archive_member_targets, unresolved_archives


def _read_asar_header(archive_path: Path) -> tuple[dict[str, Any] | None, int, int, str]:
    """Read and validate an Electron ASAR Chromium Pickle header (bounded)."""
    if not archive_path.is_file():
        return None, 0, 0, f'broken_shim_target:{archive_path}'
    try:
        file_size = archive_path.stat().st_size
    except OSError:
        return None, 0, 0, f'unreadable_archive:{archive_path}'
    if file_size <= 0:
        return None, 0, 0, f'empty_shim_target:{archive_path}'
    if file_size < 16:
        return None, 0, 0, f'invalid_asar_header:{archive_path}'
    try:
        with archive_path.open('rb') as fh:
            prefix = fh.read(16)
            if len(prefix) < 16:
                return None, 0, 0, f'invalid_asar_header:{archive_path}'
            size_pickle_len, header_pickle_size, header_payload_len, header_json_len = struct.unpack('<IIII', prefix)
            if size_pickle_len != 4:
                return None, 0, 0, f'invalid_asar_header:{archive_path}'
            if header_pickle_size < 8 or header_pickle_size > _MAX_ASAR_HEADER_BYTES:
                return None, 0, 0, f'invalid_asar_header:{archive_path}'
            if header_payload_len < 4 or header_payload_len > header_pickle_size - 4:
                return None, 0, 0, f'invalid_asar_header:{archive_path}'
            if header_json_len <= 0 or header_json_len > header_payload_len - 4:
                return None, 0, 0, f'invalid_asar_header:{archive_path}'
            data_offset = 8 + header_pickle_size
            if data_offset > file_size or 16 + header_json_len > data_offset:
                return None, 0, 0, f'truncated_asar_header:{archive_path}'
            header_raw = fh.read(header_json_len)
            if len(header_raw) != header_json_len:
                return None, 0, 0, f'truncated_asar_header:{archive_path}'
            try:
                header_obj = json.loads(header_raw.decode('utf-8'))
            except (UnicodeDecodeError, ValueError):
                return None, 0, 0, f'invalid_asar_json:{archive_path}'
            if not isinstance(header_obj, dict) or not isinstance(header_obj.get('files'), dict):
                return None, 0, 0, f'invalid_asar_index:{archive_path}'
            return header_obj, data_offset, file_size, ''
    except OSError:
        return None, 0, 0, f'unreadable_archive:{archive_path}'


def _lookup_asar_node(header_obj: dict[str, Any], parts: list[str]) -> tuple[dict[str, Any] | None, str]:
    node: Any = header_obj
    for idx, seg in enumerate(parts):
        files_map = node.get('files') if isinstance(node, dict) else None
        if not isinstance(files_map, dict) or seg not in files_map:
            return None, 'asar_member_missing'
        node = files_map[seg]
        if not isinstance(node, dict):
            return None, 'asar_member_invalid'
        if idx < len(parts) - 1 and not isinstance(node.get('files'), dict):
            return None, 'asar_member_missing'
    return node, ''


def _validate_asar_archive_member(archive_path: Path, member_rel_path: str) -> tuple[bool, str]:
    """Strictly validate an Electron ASAR archive (Chromium Pickle header) and a target member (packed or unpacked)."""
    parts = [p for p in member_rel_path.replace('\\', '/').split('/') if p]
    if not parts or len(parts) > _MAX_ASAR_PATH_DEPTH or any(p in ('.', '..') for p in parts):
        return False, f'invalid_asar_member_path:{member_rel_path}'
    header_obj, data_offset, file_size, err = _read_asar_header(archive_path)
    if err or header_obj is None:
        return False, err or f'invalid_asar_header:{archive_path}'
    node, lookup_err = _lookup_asar_node(header_obj, parts)
    if lookup_err or node is None:
        return False, f'{lookup_err}:{member_rel_path}'
    if isinstance(node.get('files'), dict):
        return False, f'asar_member_is_directory:{member_rel_path}'
    raw_size = node.get('size')
    if isinstance(raw_size, bool) or not isinstance(raw_size, int) or raw_size <= 0:
        return False, f'asar_member_empty:{member_rel_path}'
    unpacked_flag = node.get('unpacked', False)
    if not isinstance(unpacked_flag, bool):
        return False, f'asar_member_invalid:{member_rel_path}'

    is_text_script = Path(parts[-1]).suffix.lower() in ('.js', '.cjs', '.mjs', '.json')
    if unpacked_flag:
        unpacked_root = archive_path.with_name(archive_path.name + '.unpacked')
        if not unpacked_root.is_dir():
            return False, f'asar_unpacked_member_missing:{member_rel_path}'
        unpacked_file = unpacked_root.joinpath(*parts)
        try:
            resolved_root = unpacked_root.resolve(strict=True)
            resolved_file = unpacked_file.resolve(strict=True)
        except OSError:
            return False, f'asar_unpacked_member_missing:{member_rel_path}'
        if not resolved_file.is_relative_to(resolved_root):
            return False, f'asar_unpacked_member_out_of_bounds:{member_rel_path}'
        if resolved_file.is_dir():
            return False, f'asar_unpacked_member_is_directory:{member_rel_path}'
        if not resolved_file.is_file():
            return False, f'asar_unpacked_member_missing:{member_rel_path}'
        try:
            actual_size = resolved_file.stat().st_size
        except OSError:
            return False, f'asar_unpacked_member_unreadable:{member_rel_path}'
        if actual_size <= 0:
            return False, f'asar_unpacked_member_empty:{member_rel_path}'
        if actual_size != raw_size:
            return False, f'asar_unpacked_member_size_mismatch:{member_rel_path}'
        to_read = min(actual_size, _MAX_ASAR_CONTENT_SAMPLE)
        try:
            with resolved_file.open('rb') as ufh:
                sample = ufh.read(to_read)
        except OSError:
            return False, f'asar_unpacked_member_unreadable:{member_rel_path}'
        if len(sample) != to_read:
            return False, f'asar_unpacked_member_unreadable:{member_rel_path}'
        if is_text_script and (b'\x00' in sample or not sample.strip()):
            return False, f'asar_unpacked_member_corrupt_script:{member_rel_path}'
        return True, ''

    raw_offset = node.get('offset')
    if isinstance(raw_offset, bool) or raw_offset is None:
        return False, f'asar_member_invalid_offset:{member_rel_path}'
    if isinstance(raw_offset, str):
        if not raw_offset.isdigit():
            return False, f'asar_member_invalid_offset:{member_rel_path}'
        member_offset = int(raw_offset)
    elif isinstance(raw_offset, int):
        member_offset = raw_offset
    else:
        return False, f'asar_member_invalid_offset:{member_rel_path}'
    if member_offset < 0 or data_offset + member_offset + raw_size > file_size:
        return False, f'asar_member_out_of_bounds:{member_rel_path}'
    to_read = min(raw_size, _MAX_ASAR_CONTENT_SAMPLE)
    try:
        with archive_path.open('rb') as fh:
            fh.seek(data_offset + member_offset)
            sample = fh.read(to_read)
    except OSError:
        return False, f'unreadable_archive:{archive_path}'
    if len(sample) != to_read:
        return False, f'asar_member_unreadable:{member_rel_path}'
    if is_text_script and (b'\x00' in sample or not sample.strip()):
        return False, f'asar_member_corrupt_script:{member_rel_path}'
    return True, ''


def _asar_member_extra_paths_and_hints(archive_path: Path, member_rel_path: str) -> tuple[list[str], tuple[str, ...]]:
    """Return (extra_files_for_fingerprint, package_hints_from_member_and_nearest_pkg_json)."""
    extra_files: list[str] = []
    hints: list[str] = list(_extract_package_hints_from_path(member_rel_path, ''))
    seen = set(hints)

    def _add(v: str) -> None:
        s = str(v or '').strip().lower()
        if s and s not in seen:
            seen.add(s)
            hints.append(s)

    parts = [p for p in member_rel_path.replace('\\', '/').split('/') if p]
    header_obj, data_offset, file_size, err = _read_asar_header(archive_path)
    if err or header_obj is None:
        return extra_files, tuple(hints)
    node, lerr = _lookup_asar_node(header_obj, parts)
    if not lerr and isinstance(node, dict) and node.get('unpacked') is True:
        uf = archive_path.with_name(archive_path.name + '.unpacked').joinpath(*parts)
        if uf.is_file():
            extra_files.append(str(uf))
    # Bounded lookup for nearest package.json inside ASAR (up to 4 parent levels)
    for depth_up in range(1, min(len(parts), 5)):
        pkg_parts = parts[:-depth_up] + ['package.json']
        pnode, perr = _lookup_asar_node(header_obj, pkg_parts)
        if perr or not isinstance(pnode, dict) or isinstance(pnode.get('files'), dict):
            continue
        psize = pnode.get('size')
        if isinstance(psize, bool) or not isinstance(psize, int) or psize <= 0 or psize > 32768:
            break
        raw_pj: bytes = b''
        if pnode.get('unpacked') is True:
            upj = archive_path.with_name(archive_path.name + '.unpacked').joinpath(*pkg_parts)
            try:
                raw_pj = upj.read_bytes()[:32768]
            except OSError:
                raw_pj = b''
        else:
            poff = pnode.get('offset')
            if not isinstance(poff, bool) and poff is not None:
                try:
                    poff_i = int(poff)
                    if poff_i >= 0 and data_offset + poff_i + psize <= file_size:
                        with archive_path.open('rb') as fh:
                            fh.seek(data_offset + poff_i)
                            raw_pj = fh.read(psize)
                except (ValueError, OSError):
                    raw_pj = b''
        if raw_pj and b'\x00' not in raw_pj:
            try:
                pj_obj = json.loads(raw_pj.decode('utf-8-sig', errors='ignore'))
                if isinstance(pj_obj, dict):
                    pname = str(pj_obj.get('name') or '').strip()
                    if pname:
                        _add(pname)
                        if '/' in pname:
                            _add(pname.split('/', 1)[1])
            except ValueError:
                pass
        break
    return extra_files, tuple(hints)


def _inspect_resolved_target(
    parent_script: Path,
    target_path: Path,
    target_rel: str,
    *,
    entry_type: str,
    inferred_runtime: str,
    script_text: str,
    which_fn: Callable[[str], str | None],
    depth: int,
    visited: frozenset[str],
) -> CliScriptInspection:
    """Validate a resolved local target file (including extensionless npm bins and recursive wrappers)."""
    if not target_path.is_file():
        return CliScriptInspection(
            False,
            entry_type,
            target_rel=target_rel,
            target_exists=False,
            package_hints=_extract_package_hints_from_path(target_path, script_text),
            reason=f'broken_shim_target:{target_rel}',
            delegated_paths=(str(target_path),),
            has_delegation=True,
        )
    if not is_non_empty_file(target_path):
        return CliScriptInspection(
            False,
            entry_type,
            resolved_target=str(target_path),
            target_rel=target_rel,
            target_exists=True,
            package_hints=_extract_package_hints_from_path(target_path, script_text),
            reason=f'empty_shim_target:{target_rel}',
            delegated_paths=(str(target_path),),
            has_delegation=True,
        )

    parent_hints = _extract_package_hints_from_path(target_path, script_text)
    t_ext = target_path.suffix.lower()

    # Recursive bounded wrapper delegation (.cmd / .bat / .ps1)
    if t_ext in ('.cmd', '.bat', '.ps1'):
        sub = inspect_cli_script(
            target_path,
            which_fn=which_fn,
            _depth=depth + 1,
            _visited=visited,
        )
        merged_hints = tuple(dict.fromkeys((*parent_hints, *sub.package_hints)))
        merged_delegated = (str(target_path),) + tuple(p for p in sub.delegated_paths if p != str(target_path))
        if not sub.is_valid_script:
            return CliScriptInspection(
                False,
                entry_type,
                resolved_target=sub.resolved_target or str(target_path),
                target_rel=sub.target_rel or target_rel,
                target_exists=sub.target_exists,
                runtime_required=sub.runtime_required,
                runtime_available=sub.runtime_available,
                package_hints=merged_hints,
                reason=sub.reason,
                delegated_paths=merged_delegated,
                delegated_commands=sub.delegated_commands,
                has_delegation=True,
            )
        return CliScriptInspection(
            True,
            entry_type,
            resolved_target=sub.resolved_target or str(target_path),
            target_rel=sub.target_rel or target_rel,
            target_exists=True,
            runtime_required=sub.runtime_required,
            runtime_available=sub.runtime_available,
            package_hints=merged_hints,
            reason=sub.reason,
            delegated_paths=merged_delegated,
            delegated_commands=sub.delegated_commands,
            has_delegation=True,
        )

    if t_ext == '.exe':
        if not has_valid_pe_structure(target_path):
            return CliScriptInspection(
                False,
                entry_type,
                resolved_target=str(target_path),
                target_rel=target_rel,
                target_exists=True,
                package_hints=parent_hints,
                reason=f'invalid_shim_target_pe:{target_rel}',
                delegated_paths=(str(target_path),),
                has_delegation=True,
            )
        return CliScriptInspection(
            True,
            entry_type,
            resolved_target=str(target_path),
            target_rel=target_rel,
            target_exists=True,
            package_hints=parent_hints,
            delegated_paths=(str(target_path),),
            has_delegation=True,
        )

    if t_ext in ('.js', '.cjs', '.mjs'):
        try:
            raw = target_path.read_bytes()[:16384]
        except OSError:
            return CliScriptInspection(False, entry_type, target_rel=target_rel, target_exists=False, reason='unreadable_shim_target', delegated_paths=(str(target_path),), has_delegation=True)
        if not raw or b'\x00' in raw:
            return CliScriptInspection(False, entry_type, resolved_target=str(target_path), target_rel=target_rel, target_exists=True, reason='invalid_script_content', delegated_paths=(str(target_path),), has_delegation=True)
        has_node = _check_runtime_available('Node.js', parent_script.parent, target_path.parent, which_fn)
        return CliScriptInspection(
            True,
            entry_type,
            resolved_target=str(target_path),
            target_rel=target_rel,
            target_exists=True,
            runtime_required='Node.js',
            runtime_available=has_node,
            package_hints=parent_hints,
            reason='' if has_node else 'missing_node_runtime',
            delegated_paths=(str(target_path),),
            has_delegation=True,
        )

    if t_ext == '.py':
        try:
            raw = target_path.read_bytes()[:16384]
        except OSError:
            return CliScriptInspection(False, entry_type, target_rel=target_rel, target_exists=False, reason='unreadable_shim_target', delegated_paths=(str(target_path),), has_delegation=True)
        if not raw or b'\x00' in raw:
            return CliScriptInspection(False, entry_type, resolved_target=str(target_path), target_rel=target_rel, target_exists=True, reason='invalid_script_content', delegated_paths=(str(target_path),), has_delegation=True)
        has_py = _check_runtime_available('Python', parent_script.parent, target_path.parent, which_fn)
        return CliScriptInspection(
            True,
            entry_type,
            resolved_target=str(target_path),
            target_rel=target_rel,
            target_exists=True,
            runtime_required='Python',
            runtime_available=has_py,
            package_hints=parent_hints,
            reason='' if has_py else 'missing_python_runtime',
            delegated_paths=(str(target_path),),
            has_delegation=True,
        )

    if t_ext == '':
        # Extensionless target (e.g. npm bin/cline with #!/usr/bin/env node, or native PE binary)
        if has_valid_pe_structure(target_path):
            return CliScriptInspection(
                True,
                entry_type,
                resolved_target=str(target_path),
                target_rel=target_rel,
                target_exists=True,
                package_hints=parent_hints,
                delegated_paths=(str(target_path),),
                has_delegation=True,
            )
        try:
            raw = target_path.read_bytes()[:16384]
        except OSError:
            return CliScriptInspection(False, entry_type, target_rel=target_rel, target_exists=False, reason='unreadable_shim_target', delegated_paths=(str(target_path),), has_delegation=True)
        if not raw or b'\x00' in raw:
            return CliScriptInspection(False, entry_type, resolved_target=str(target_path), target_rel=target_rel, target_exists=True, reason='invalid_extensionless_target', delegated_paths=(str(target_path),), has_delegation=True)
        req_rt = _infer_shebang_runtime(raw) or inferred_runtime
        if not req_rt:
            return CliScriptInspection(
                False,
                entry_type,
                resolved_target=str(target_path),
                target_rel=target_rel,
                target_exists=True,
                package_hints=parent_hints,
                reason='invalid_extensionless_target',
                delegated_paths=(str(target_path),),
                has_delegation=True,
            )
        rt_ok = _check_runtime_available(req_rt, parent_script.parent, target_path.parent, which_fn)
        return CliScriptInspection(
            True,
            entry_type,
            resolved_target=str(target_path),
            target_rel=target_rel,
            target_exists=True,
            runtime_required=req_rt,
            runtime_available=rt_ok,
            package_hints=parent_hints,
            reason='' if rt_ok else f'missing_{req_rt.lower().split(".")[0]}_runtime',
            delegated_paths=(str(target_path),),
            has_delegation=True,
        )

    return CliScriptInspection(
        False,
        entry_type,
        resolved_target=str(target_path),
        target_rel=target_rel,
        target_exists=True,
        package_hints=parent_hints,
        reason=f'unsupported_target_extension:{t_ext}',
        delegated_paths=(str(target_path),),
        has_delegation=True,
    )


def inspect_cli_script(
    path: Path,
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
    _depth: int = 0,
    _visited: frozenset[str] = frozenset(),
) -> CliScriptInspection:
    """Read-only structural, bounded delegation, & target inspection of a CLI executable or wrapper script."""
    cur_key = canonical_path_key(path)
    if cur_key and cur_key in _visited:
        return CliScriptInspection(False, 'cmd_wrapper', target_exists=False, reason='cyclic_wrapper')
    if _depth > 6:
        return CliScriptInspection(False, 'cmd_wrapper', target_exists=False, reason='wrapper_depth_exceeded')
    next_visited = _visited | ({cur_key} if cur_key else set())

    ext = path.suffix.lower()
    if ext == '.exe':
        if not has_valid_pe_structure(path):
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='invalid_pe_executable')
        return CliScriptInspection(True, 'exe', resolved_target=str(path), target_exists=True)

    if ext in ('.js', '.cjs', '.mjs'):
        try:
            raw = path.read_bytes()[:16384]
        except OSError:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='unreadable_script')
        if not raw or b'\x00' in raw:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='invalid_script_content')
        has_node = bool(which_fn('node') or which_fn('node.exe'))
        hints = _extract_package_hints_from_path(path)
        return CliScriptInspection(
            True,
            'node_script',
            resolved_target=str(path),
            target_exists=True,
            runtime_required='Node.js',
            runtime_available=has_node,
            package_hints=hints,
            reason='' if has_node else 'missing_node_runtime',
        )

    if ext == '.py':
        try:
            raw = path.read_bytes()[:16384]
        except OSError:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='unreadable_script')
        if not raw or b'\x00' in raw:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='invalid_script_content')
        has_py = bool(which_fn('python') or which_fn('python3') or which_fn('python.exe'))
        return CliScriptInspection(
            True,
            'python_script',
            resolved_target=str(path),
            target_exists=True,
            runtime_required='Python',
            runtime_available=has_py,
            reason='' if has_py else 'missing_python_runtime',
        )

    if ext == '.ps1':
        try:
            raw = path.read_bytes()[:16384]
        except OSError:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='unreadable_script')
        if not raw or b'\x00' in raw:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='invalid_script_content')
        text = raw.decode('utf-8-sig', errors='ignore')
        if not text.strip():
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='empty_shim')
        has_ps = bool(which_fn('pwsh') or which_fn('powershell') or which_fn('powershell.exe'))
        rel_targets: list[str] = []
        for m in _PS1_BASEDIR_TARGET_RE.finditer(text):
            rel = m.group(1).replace('/', '\\').lstrip('\\').rstrip('\\')
            if not rel or Path(rel).name.lower() in _RUNTIME_HELPER_EXES:
                continue
            if rel not in rel_targets:
                rel_targets.append(rel)
        if rel_targets:
            found_target: Path | None = None
            found_rel = rel_targets[0]
            for rel in rel_targets:
                cand = path.parent / rel
                if cand.is_file():
                    found_target = cand
                    found_rel = rel
                    break
            inferred_rt = 'Node.js' if ('node' in text.lower() and 'node_modules' in text.lower()) else ''
            target_insp = _inspect_resolved_target(
                path,
                found_target if found_target is not None else (path.parent / found_rel),
                found_rel,
                entry_type='ps1_shim',
                inferred_runtime=inferred_rt,
                script_text=text,
                which_fn=which_fn,
                depth=_depth,
                visited=next_visited,
            )
            if not target_insp.is_valid_script:
                return target_insp
            if not has_ps and target_insp.runtime_available:
                return CliScriptInspection(
                    True,
                    'ps1_shim',
                    resolved_target=target_insp.resolved_target,
                    target_rel=target_insp.target_rel,
                    target_exists=True,
                    runtime_required='PowerShell',
                    runtime_available=False,
                    package_hints=target_insp.package_hints,
                    reason='missing_powershell_runtime',
                    delegated_paths=target_insp.delegated_paths,
                    delegated_commands=target_insp.delegated_commands,
                    has_delegation=True,
                )
            return target_insp
        return CliScriptInspection(
            True,
            'ps1',
            resolved_target=str(path),
            target_exists=True,
            runtime_required='PowerShell',
            runtime_available=has_ps,
            package_hints=_extract_package_hints_from_path(path, text),
            reason='' if has_ps else 'missing_powershell_runtime',
        )

    if ext in ('.cmd', '.bat'):
        try:
            raw = path.read_bytes()[:16384]
        except OSError:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='unreadable_shim')
        if not raw or b'\x00' in raw:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='invalid_batch_script')
        text = raw.decode('utf-8-sig', errors='ignore')
        if not text.strip():
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='empty_shim')

        parsed = _analyze_batch_script(path, text)
        compound_launches: list[tuple[Path, list[Path]]] = parsed['compound_launches']
        rel_targets: list[tuple[str, str]] = parsed['rel_targets']
        explicit_targets: list[tuple[Path, str]] = parsed['explicit_targets']
        opt_rel_targets: list[tuple[str, str]] = parsed['optional_rel_targets']
        opt_explicit_targets: list[tuple[Path, str]] = parsed['optional_explicit_targets']

        # 0) Compound launch: custom bundled runtime EXE + required script args (e.g. --require CJS) + linked main entry
        if compound_launches:
            cl = compound_launches[0]
            host_exe: Path = cl['host_exe']
            req_scripts: list[Path] = cl['req_scripts']
            non_require_scripts: list[Path] = cl.get('non_require_scripts') or []
            unresolved_targets: list[str] = cl['unresolved_targets']
            archive_targets: list[Path] = cl['archive_targets']
            archive_member_targets: list[tuple[Path, str]] = cl.get('archive_member_targets') or []
            unresolved_archives: list[str] = cl['unresolved_archives']
            has_only_preload_requires: bool = bool(cl['has_only_preload_requires'])

            # Identity hints MUST come strictly from the actual main entry (never from host EXE, preload CJS, or arbitrary SET vars)
            entry_hints_list: list[str] = []
            identity_targets_list: list[str] = []
            extra_delegated_files: list[str] = []
            if archive_member_targets:
                for arch, member_rel in archive_member_targets:
                    identity_targets_list.append(member_rel)
                    for h in _extract_package_hints_from_path(member_rel, ''):
                        if h not in entry_hints_list:
                            entry_hints_list.append(h)
            elif non_require_scripts:
                for nrs in non_require_scripts:
                    identity_targets_list.append(str(nrs))
                    for h in _extract_package_hints_from_path(nrs, ''):
                        if h not in entry_hints_list:
                            entry_hints_list.append(h)
            hints = tuple(entry_hints_list)
            all_delegated = (
                tuple(str(p) for p in archive_targets)
                + tuple(str(p) for p in req_scripts)
                + (str(host_exe),)
            )
            if not host_exe.is_file():
                return CliScriptInspection(
                    False,
                    'cmd_wrapper',
                    target_rel=str(host_exe),
                    target_exists=False,
                    package_hints=hints,
                    reason=f'broken_shim_target:{host_exe}',
                    delegated_paths=all_delegated,
                    has_delegation=True,
                    identity_targets=tuple(identity_targets_list),
                )
            if not has_valid_pe_structure(host_exe):
                return CliScriptInspection(
                    False,
                    'cmd_wrapper',
                    resolved_target=str(host_exe),
                    target_rel=str(host_exe),
                    target_exists=True,
                    package_hints=hints,
                    reason=f'invalid_shim_target_pe:{host_exe}',
                    delegated_paths=all_delegated,
                    has_delegation=True,
                    identity_targets=tuple(identity_targets_list),
                )
            if unresolved_targets:
                return CliScriptInspection(
                    False,
                    'cmd_wrapper',
                    target_rel=unresolved_targets[0],
                    target_exists=False,
                    package_hints=hints,
                    reason=f'unresolved_dynamic_target:{unresolved_targets[0]}',
                    delegated_paths=all_delegated,
                    has_delegation=True,
                    identity_targets=tuple(identity_targets_list),
                )
            if unresolved_archives:
                return CliScriptInspection(
                    False,
                    'cmd_wrapper',
                    target_rel=unresolved_archives[0],
                    target_exists=False,
                    package_hints=hints,
                    reason=f'unresolved_archive_target:{unresolved_archives[0]}',
                    delegated_paths=all_delegated,
                    has_delegation=True,
                    identity_targets=tuple(identity_targets_list),
                )
            for sc in req_scripts:
                if not sc.is_file():
                    return CliScriptInspection(
                        False,
                        'cmd_wrapper',
                        target_rel=str(sc),
                        target_exists=False,
                        package_hints=hints,
                        reason=f'broken_shim_target:{sc}',
                        delegated_paths=all_delegated,
                        has_delegation=True,
                        identity_targets=tuple(identity_targets_list),
                    )
                if not is_non_empty_file(sc):
                    return CliScriptInspection(
                        False,
                        'cmd_wrapper',
                        resolved_target=str(sc),
                        target_rel=str(sc),
                        target_exists=True,
                        package_hints=hints,
                        reason=f'empty_shim_target:{sc}',
                        delegated_paths=all_delegated,
                        has_delegation=True,
                        identity_targets=tuple(identity_targets_list),
                    )
                try:
                    sc_raw = sc.read_bytes()[:16384]
                except OSError:
                    return CliScriptInspection(
                        False,
                        'cmd_wrapper',
                        target_rel=str(sc),
                        target_exists=False,
                        package_hints=hints,
                        reason='unreadable_shim_target',
                        delegated_paths=all_delegated,
                        has_delegation=True,
                        identity_targets=tuple(identity_targets_list),
                    )
                if not sc_raw or b'\x00' in sc_raw:
                    return CliScriptInspection(
                        False,
                        'cmd_wrapper',
                        resolved_target=str(sc),
                        target_rel=str(sc),
                        target_exists=True,
                        package_hints=hints,
                        reason='invalid_script_content',
                        delegated_paths=all_delegated,
                        has_delegation=True,
                        identity_targets=tuple(identity_targets_list),
                    )
            for arch, member_rel in archive_member_targets:
                ok_asar, asar_reason = _validate_asar_archive_member(arch, member_rel)
                if not ok_asar:
                    return CliScriptInspection(
                        False,
                        'cmd_wrapper',
                        resolved_target=str(arch) if arch.is_file() else '',
                        target_rel=f'{arch}/{member_rel}',
                        target_exists=arch.is_file(),
                        package_hints=hints,
                        reason=asar_reason,
                        delegated_paths=all_delegated,
                        has_delegation=True,
                        identity_targets=tuple(identity_targets_list),
                    )
                extra_f, extra_h = _asar_member_extra_paths_and_hints(arch, member_rel)
                for ef in extra_f:
                    if ef not in extra_delegated_files:
                        extra_delegated_files.append(ef)
                for eh in extra_h:
                    if eh not in entry_hints_list:
                        entry_hints_list.append(eh)
            hints = tuple(entry_hints_list)
            all_delegated = all_delegated + tuple(extra_delegated_files)
            if has_only_preload_requires and not archive_member_targets:
                return CliScriptInspection(
                    False,
                    'cmd_wrapper',
                    resolved_target=str(req_scripts[0]) if req_scripts else '',
                    target_rel=str(req_scripts[0]) if req_scripts else '',
                    target_exists=True,
                    package_hints=hints,
                    reason='missing_main_entry_evidence',
                    delegated_paths=all_delegated,
                    has_delegation=True,
                    identity_targets=tuple(identity_targets_list),
                )
            if has_only_preload_requires and archive_member_targets:
                arch0, mem0 = archive_member_targets[0]
                primary_target = f'{arch0}\\{mem0.replace("/", "\\")}'
            elif non_require_scripts:
                primary_target = str(non_require_scripts[0])
            else:
                primary_target = str(req_scripts[0])
            return CliScriptInspection(
                True,
                'cmd_wrapper',
                resolved_target=primary_target,
                target_rel=primary_target,
                target_exists=True,
                runtime_required='',
                runtime_available=True,
                package_hints=hints,
                delegated_paths=all_delegated,
                has_delegation=True,
                identity_targets=tuple(identity_targets_list),
            )

        # 1) Unconditional primary targets take precedence over conditional if-exist hooks
        if rel_targets:
            chosen_rel, chosen_rt = rel_targets[0]
            chosen_cand = path.parent / chosen_rel
            for rel, rt in rel_targets:
                cand = path.parent / rel
                if cand.is_file():
                    chosen_rel, chosen_rt, chosen_cand = rel, rt, cand
                    break
            return _inspect_resolved_target(
                path,
                chosen_cand,
                chosen_rel,
                entry_type='cmd_shim',
                inferred_runtime=chosen_rt or parsed['inferred_runtime'],
                script_text=text,
                which_fn=which_fn,
                depth=_depth,
                visited=next_visited,
            )

        if explicit_targets:
            chosen_cand, chosen_rt = explicit_targets[0]
            for cand, rt in explicit_targets:
                if cand.is_file():
                    chosen_cand, chosen_rt = cand, rt
                    break
            return _inspect_resolved_target(
                path,
                chosen_cand,
                str(chosen_cand),
                entry_type='cmd_wrapper',
                inferred_runtime=chosen_rt or parsed['inferred_runtime'],
                script_text=text,
                which_fn=which_fn,
                depth=_depth,
                visited=next_visited,
            )

        # 2) Fallback to conditional if-exist targets ONLY when no unconditional primary launch target exists
        if opt_rel_targets:
            chosen_rel, chosen_rt = opt_rel_targets[0]
            chosen_cand = path.parent / chosen_rel
            for rel, rt in opt_rel_targets:
                cand = path.parent / rel
                if cand.is_file():
                    chosen_rel, chosen_rt, chosen_cand = rel, rt, cand
                    break
            return _inspect_resolved_target(
                path,
                chosen_cand,
                chosen_rel,
                entry_type='cmd_shim',
                inferred_runtime=chosen_rt or parsed['inferred_runtime'],
                script_text=text,
                which_fn=which_fn,
                depth=_depth,
                visited=next_visited,
            )

        if opt_explicit_targets:
            chosen_cand, chosen_rt = opt_explicit_targets[0]
            for cand, rt in opt_explicit_targets:
                if cand.is_file():
                    chosen_cand, chosen_rt = cand, rt
                    break
            return _inspect_resolved_target(
                path,
                chosen_cand,
                str(chosen_cand),
                entry_type='cmd_wrapper',
                inferred_runtime=chosen_rt or parsed['inferred_runtime'],
                script_text=text,
                which_fn=which_fn,
                depth=_depth,
                visited=next_visited,
            )

        if parsed['unresolved_dynamic_targets'] and not parsed['has_launch_action']:
            return CliScriptInspection(
                False,
                'cmd_wrapper',
                target_rel=parsed['unresolved_dynamic_targets'][0],
                target_exists=False,
                reason='dynamic_unverified_target',
            )

        if not parsed['has_launch_action']:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='no_launch_action')

        inferred_rt = parsed['inferred_runtime']
        rt_ok = _check_runtime_available(inferred_rt, path.parent, None, which_fn) if inferred_rt else True
        return CliScriptInspection(
            True,
            'cmd_wrapper',
            resolved_target=str(path),
            target_exists=True,
            runtime_required=inferred_rt,
            runtime_available=rt_ok,
            package_hints=_extract_package_hints_from_path(path, text),
            reason='' if rt_ok else f'missing_{inferred_rt.lower().split(".")[0]}_runtime',
            delegated_commands=parsed['delegated_commands'],
            has_delegation=bool(parsed['delegated_commands']),
        )

    if ext == '':
        if has_valid_pe_structure(path):
            return CliScriptInspection(True, 'extensionless_binary', resolved_target=str(path), target_exists=True)
        try:
            raw = path.read_bytes()[:16384]
        except OSError:
            return CliScriptInspection(False, 'invalid', target_exists=False, reason='unreadable_script')
        if raw.startswith(b'#!'):
            text = raw.decode('utf-8-sig', errors='ignore')
            req_rt = _infer_shebang_runtime(raw)
            rt_ok = _check_runtime_available(req_rt, path.parent, None, which_fn) if req_rt else True
            return CliScriptInspection(
                True,
                'shebang_script',
                resolved_target=str(path),
                target_exists=True,
                runtime_required=req_rt,
                runtime_available=rt_ok,
                package_hints=_extract_package_hints_from_path(path, text),
                reason='' if rt_ok else f'missing_{req_rt.lower().split(".")[0]}_runtime',
            )
        return CliScriptInspection(False, 'invalid', target_exists=False, reason='invalid_extensionless_file')

    return CliScriptInspection(False, 'invalid', target_exists=False, reason=f'unsupported_extension:{ext}')


def check_cli_candidate(
    path: Path,
    *,
    desktop_paths: set[str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    defn: Any = None,
) -> tuple[bool, str, bool, str]:
    """Validate a CLI executable/script and check its runtime dependency.

    Returns (valid, runtime_required, runtime_available, reason).
    """
    if not is_non_empty_file(path):
        return False, '', False, 'file_missing_or_empty'
    if desktop_paths and canonical_path_key(path) in desktop_paths:
        return False, '', False, 'same_as_desktop_gui'
    if is_installer_or_uninstaller_name(path):
        return False, '', False, 'installer_or_uninstaller'

    insp = inspect_cli_script(path, which_fn=which_fn)
    if not insp.is_valid_script:
        return False, insp.runtime_required, False, insp.reason or 'invalid_cli_script'
    if defn is not None and insp.identity_targets:
        out = validate_cli_candidate(
            path,
            defn,
            desktop_paths=desktop_paths,
            which_fn=which_fn,
            allow_confirmed=False,
        )
        if not out.ok or out.validation_status != 'verified':
            return False, insp.runtime_required, False, out.error_code or 'compound_entry_unverified'
    return True, insp.runtime_required, insp.runtime_available, insp.reason


_CLI_ONLY_PATH_MARKERS = frozenset({
    '.local', 'npm', 'pnpm', 'yarn', 'node_modules', '.bun', '.cargo',
    'shims', 'chocolatey', 'winget', 'cli', 'scripts',
})

_DESKTOP_BUNDLE_MARKERS = (
    'resources', 'locales', 'app.asar', 'chrome_100_percent.pak',
    'icudtl.dat', 'Update.exe', 'WebView2Loader.dll',
)


def has_desktop_bundle_structure(path: Path) -> bool:
    """Check whether path sits inside a typical Desktop app install directory (Electron/Tauri/Squirrel/MSIX)."""
    parent = path.parent
    try:
        for marker in _DESKTOP_BUNDLE_MARKERS:
            if (parent / marker).exists():
                return True
        if parent.name.lower().startswith('app-') and (parent.parent / 'Update.exe').exists():
            return True
        if 'windowsapps' in str(parent).lower():
            return True
    except OSError:
        return False
    return False


def is_likely_cli_only_path(path: Path, *, pe_info: PEVersionInfo | None = None, manual_cli_keys: set[str] | None = None) -> bool:
    """Return True when an executable path clearly belongs to a CLI installation rather than a Desktop GUI app."""
    key = canonical_path_key(path)
    if manual_cli_keys and key in manual_cli_keys:
        return True
    if has_desktop_bundle_structure(path):
        return False
    parts = [p.lower() for p in path.parts[:-1]]
    parts_set = set(parts)
    if parts_set & _CLI_ONLY_PATH_MARKERS:
        return True
    # Classic ~/.local/bin/<exe> or .../bin/<exe> without desktop bundle siblings
    if parts and parts[-1] == 'bin':
        return True
    if pe_info is not None:
        blob = f'{pe_info.product_name} {pe_info.file_description}'.lower()
        if any(tok in blob for tok in ('claude code', 'command line', 'cli')):
            return True
    return False


def path_looks_suspicious(path: Path) -> bool:
    parts = {p.lower() for p in path.parts[:-1]}
    return bool(parts & _SUSPICIOUS_PATH_PARTS)


# ---------------------------------------------------------------------------
# Unified Validation Service (shared across manual, auto-discovery, & invoke)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ValidationOutcome:
    ok: bool
    validation_status: str
    error_code: str = ''
    error_message: str = ''
    confidence: str = 'high'  # high | medium | low
    verified: bool = False
    requires_confirmation: bool = False
    pe_info: PEVersionInfo = PEVersionInfo()
    expected_product: str = ''
    detected_product: str = ''
    runtime_required: str = ''
    runtime_available: bool = True
    path: str = ''
    normalized_path: str = ''
    entry_type: str = ''
    resolved_target: str = ''
    target_exists: bool = True


def _agent_expected_desktop_exes(defn: Any) -> tuple[str, ...]:
    if defn is None:
        return ()
    return tuple(getattr(defn, 'desktop_exe_names', ()) or ()) + tuple(
        getattr(defn, 'compatible_desktop_exe_names', ()) or ()
    )


def _agent_identity_keywords(defn: Any) -> tuple[str, ...]:
    if defn is None:
        return ()
    raw = (
        getattr(defn, 'display_name', ''),
        *(getattr(defn, 'product_keywords', ()) or ()),
        *(getattr(defn, 'publishers', ()) or ()),
        *(getattr(defn, 'historical_names', ()) or ()),
        *(getattr(defn, 'aliases', ()) or ()),
    )
    return tuple(k.strip().lower() for k in raw if str(k or '').strip())


def validate_desktop_candidate(
    path: Path,
    defn: Any = None,
    *,
    pe_reader: Callable[[Path], PEVersionInfo] = read_pe_version_info,
    allow_confirmed: bool = False,
    manual_cli_keys: set[str] | None = None,
) -> ValidationOutcome:
    """Unified Desktop executable validator: file type, PE structure, product identity, channel."""
    display_name = getattr(defn, 'display_name', '') or getattr(defn, 'agent_id', '') or ''
    if path.is_dir():
        return ValidationOutcome(
            ok=False,
            validation_status='path_invalid',
            error_code='MANUAL_PATH_INVALID',
            error_message=f'请选择可执行文件而非目录：{path}',
            confidence='low',
            expected_product=display_name,
        )
    if not path.exists():
        return ValidationOutcome(
            ok=False,
            validation_status='path_invalid',
            error_code='MANUAL_PATH_NOT_FOUND',
            error_message=f'指定的可执行文件不存在：{path}',
            confidence='low',
            expected_product=display_name,
        )
    if not is_non_empty_file(path):
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'指定的文件为空或不可读：{path}',
            confidence='low',
            expected_product=display_name,
        )
    ext = path.suffix.lower()
    if ext != '.exe':
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_file_type',
            error_code='INVALID_FILE_TYPE',
            error_message=f'请选择有效的 Windows 桌面应用程序（.exe），不能使用 {ext or "无扩展名"} 文件：{path.name}',
            confidence='low',
            expected_product=display_name,
        )
    if is_generic_host_exe(path.name):
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'不能将通用宿主程序（{path.name}）指定为桌面端主程序',
            confidence='low',
            expected_product=display_name,
        )
    if is_installer_or_uninstaller_name(path):
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'不能将安装程序、卸载程序或更新器（{path.name}）指定为桌面端主程序',
            confidence='low',
            expected_product=display_name,
        )
    if not has_valid_pe_structure(path, allow_dll=False):
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'指定的文件不是有效的 Windows 可执行程序（PE）：{path}',
            confidence='low',
            expected_product=display_name,
        )

    pe = pe_reader(path)
    if not pe.is_pe:
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'指定的文件未通过 PE 结构验证：{path}',
            confidence='low',
            pe_info=pe,
            expected_product=display_name,
        )

    meta_blob = ' '.join(
        x for x in (pe.product_name, pe.company_name, pe.file_description, pe.original_filename) if x
    ).lower()
    if meta_blob and _INSTALLER_DESC_RE.search(meta_blob):
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'目标程序元数据表明其为安装/卸载或更新工具：{pe.file_description or pe.product_name}',
            confidence='low',
            pe_info=pe,
            expected_product=display_name,
        )

    if defn is not None:
        excludes = tuple(e.lower() for e in (getattr(defn, 'exclude_keywords', ()) or ()) if e)
        if excludes and meta_blob:
            for bad in excludes:
                if bad in meta_blob:
                    detected = pe.product_name or pe.file_description or path.name
                    return ValidationOutcome(
                        ok=False,
                        validation_status='identity_mismatch',
                        error_code='IDENTITY_MISMATCH',
                        error_message=f'产品身份不匹配：目标为 {display_name}，实际程序为 {detected}',
                        confidence='low',
                        pe_info=pe,
                        expected_product=display_name,
                        detected_product=detected,
                    )

        expected_exes = _agent_expected_desktop_exes(defn)
        expected_low = {e.lower() for e in expected_exes}
        cli_low = {e.lower() for e in (getattr(defn, 'cli_exe_names', ()) or ())}
        overlapping = bool(expected_low & cli_low)

        # Reject CLI-only executable masquerading as Desktop GUI
        if overlapping and is_likely_cli_only_path(path, pe_info=pe, manual_cli_keys=manual_cli_keys):
            return ValidationOutcome(
                ok=False,
                validation_status='channel_mismatch',
                error_code='CHANNEL_MISMATCH',
                error_message=f'渠道类型不匹配：{path.name} 为 CLI 程序路径，不能作为 {display_name} 桌面端',
                confidence='low',
                pe_info=pe,
                expected_product=display_name,
                detected_product=pe.product_name or path.name,
            )

        kw_list = _agent_identity_keywords(defn)
        if meta_blob:
            if kw_list:
                if any(k in meta_blob for k in kw_list):
                    return ValidationOutcome(
                        ok=True,
                        validation_status='verified',
                        confidence='high',
                        verified=True,
                        pe_info=pe,
                        expected_product=display_name,
                        detected_product=pe.product_name or display_name,
                    )
                if pe.product_name or pe.company_name:
                    detected = pe.product_name or pe.company_name
                    return ValidationOutcome(
                        ok=False,
                        validation_status='identity_mismatch',
                        error_code='IDENTITY_MISMATCH',
                        error_message=f'产品身份不匹配：目标为 {display_name}，实际程序为 {detected}',
                        confidence='low',
                        pe_info=pe,
                        expected_product=display_name,
                        detected_product=detected,
                    )
            exe_match = (not expected_low) or (path.name.lower() in expected_low)
            return ValidationOutcome(
                ok=True,
                validation_status='verified' if exe_match else 'valid_unverified',
                confidence='high' if exe_match else 'medium',
                verified=exe_match,
                pe_info=pe,
                expected_product=display_name,
                detected_product=pe.product_name or path.name,
            )

        # Valid PE without embedded version metadata (e.g. stripped binary)
        exe_match = (not expected_low) or (path.name.lower() in expected_low)
        if exe_match:
            return ValidationOutcome(
                ok=True,
                validation_status='valid_unverified',
                confidence='medium',
                verified=False,
                pe_info=pe,
                expected_product=display_name,
                detected_product=path.name,
            )
        if allow_confirmed:
            return ValidationOutcome(
                ok=True,
                validation_status='valid_unverified',
                confidence='low',
                verified=False,
                pe_info=pe,
                expected_product=display_name,
                detected_product=path.name,
            )
        return ValidationOutcome(
            ok=False,
            validation_status='pending_confirmation',
            error_code='PENDING_CONFIRMATION',
            error_message=f'文件 {path.name} 是有效的可执行程序，但缺少可确认属于 {display_name} 的产品元数据，需确认后保存',
            confidence='low',
            verified=False,
            requires_confirmation=True,
            pe_info=pe,
            expected_product=display_name,
            detected_product=path.name,
        )

    # Custom/unknown agent (not in catalog): valid PE is accepted as valid_unverified
    return ValidationOutcome(
        ok=True,
        validation_status='valid_unverified',
        confidence='medium',
        verified=False,
        pe_info=pe,
        expected_product=display_name,
        detected_product=pe.product_name or path.name,
    )


@lru_cache(maxsize=1)
def _cli_identity_index() -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, str]]:
    """Build catalog-driven reverse index from CLI stems & package tokens to agent IDs."""
    from .catalog import build_agent_catalog

    stem_to_agents: dict[str, set[str]] = {}
    pkg_to_agents: dict[str, set[str]] = {}
    display_by_id: dict[str, str] = {}

    def _add_stem(stem: str, aid: str) -> None:
        s = str(stem or '').strip().lower()
        if s and s not in _GENERIC_ENTRY_STEMS and len(s) >= 2:
            stem_to_agents.setdefault(s, set()).add(aid)

    def _add_pkg(pkg: str, aid: str) -> None:
        p = str(pkg or '').strip().lower()
        if p and p not in _GENERIC_ENTRY_STEMS and len(p) >= 2:
            pkg_to_agents.setdefault(p, set()).add(aid)

    for d in build_agent_catalog():
        aid = d.agent_id.lower()
        display_by_id[aid] = d.display_name or d.agent_id
        for cmd in d.cli_commands:
            _add_stem(cmd, aid)
            _add_pkg(cmd, aid)
        for exe in d.cli_exe_names:
            _add_stem(Path(exe).stem, aid)
        for rel in d.default_cli_rel:
            _add_stem(Path(rel).stem, aid)
            for m in _NODE_MODULES_PKG_RE.finditer(rel):
                pkg = m.group(1).replace('\\', '/').strip('/').lower()
                _add_pkg(pkg, aid)
                if '/' in pkg:
                    _add_pkg(pkg.split('/', 1)[1], aid)
        for pat in d.bundled_cli_patterns:
            _add_stem(Path(pat).stem, aid)
        _add_pkg(aid, aid)
        for al in d.aliases:
            _add_pkg(al, aid)
        for hn in d.historical_names:
            _add_pkg(hn, aid)
        for kw in d.product_keywords:
            _add_pkg(kw, aid)

    return stem_to_agents, pkg_to_agents, display_by_id


def _own_cli_tokens_for_defn(defn: Any) -> tuple[set[str], set[str]]:
    own_stems: set[str] = set()
    own_pkgs: set[str] = set()
    if defn is None:
        return own_stems, own_pkgs
    aid = str(getattr(defn, 'agent_id', '') or '').strip().lower()
    if aid:
        own_pkgs.add(aid)
    for cmd in (getattr(defn, 'cli_commands', ()) or ()):
        c = str(cmd or '').strip().lower()
        if c:
            own_stems.add(c)
            own_pkgs.add(c)
    for exe in (getattr(defn, 'cli_exe_names', ()) or ()):
        s = Path(str(exe)).stem.lower()
        if s:
            own_stems.add(s)
    for rel in (getattr(defn, 'default_cli_rel', ()) or ()):
        s = Path(str(rel)).stem.lower()
        if s:
            own_stems.add(s)
        for m in _NODE_MODULES_PKG_RE.finditer(str(rel)):
            pkg = m.group(1).replace('\\', '/').strip('/').lower()
            own_pkgs.add(pkg)
            if '/' in pkg:
                own_pkgs.add(pkg.split('/', 1)[1])
    for pat in (getattr(defn, 'bundled_cli_patterns', ()) or ()):
        s = Path(str(pat)).stem.lower()
        if s:
            own_stems.add(s)
    for field_name in ('aliases', 'historical_names', 'product_keywords'):
        for item in (getattr(defn, field_name, ()) or ()):
            v = str(item or '').strip().lower()
            if v:
                own_pkgs.add(v)
    return own_stems, own_pkgs


def validate_cli_candidate(
    path: Path,
    defn: Any = None,
    *,
    desktop_paths: set[str] | None = None,
    pe_reader: Callable[[Path], PEVersionInfo] = read_pe_version_info,
    which_fn: Callable[[str], str | None] = shutil.which,
    allow_confirmed: bool = False,
) -> ValidationOutcome:
    """Unified CLI executable/script validator: file type, GUI/CLI separation, shim/runtime, identity."""
    display_name = getattr(defn, 'display_name', '') or getattr(defn, 'agent_id', '') or ''
    norm_key = canonical_path_key(path)
    if path.is_dir():
        return ValidationOutcome(
            ok=False,
            validation_status='path_invalid',
            error_code='MANUAL_PATH_INVALID',
            error_message=f'请选择 CLI 可执行文件或脚本而非目录：{path}',
            confidence='low',
            expected_product=display_name,
            path=str(path),
            normalized_path=norm_key,
            target_exists=False,
        )
    if not path.exists():
        return ValidationOutcome(
            ok=False,
            validation_status='path_invalid',
            error_code='MANUAL_PATH_NOT_FOUND',
            error_message=f'指定的 CLI 文件不存在：{path}',
            confidence='low',
            expected_product=display_name,
            path=str(path),
            normalized_path=norm_key,
            target_exists=False,
        )
    if not is_non_empty_file(path):
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'指定的 CLI 文件为空或不可读：{path}',
            confidence='low',
            expected_product=display_name,
            path=str(path),
            normalized_path=norm_key,
            target_exists=False,
        )

    # 1. GUI vs CLI same-file protection (resolves case, env vars, NTFS junctions & symlinks)
    if desktop_paths and norm_key in desktop_paths:
        return ValidationOutcome(
            ok=False,
            validation_status='channel_mismatch',
            error_code='CHANNEL_MISMATCH',
            error_message=f'渠道类型不匹配：{path.name} 已作为桌面端 GUI 程序，不能同时作为 CLI 入口',
            confidence='low',
            expected_product=display_name,
            detected_product=path.name,
            path=str(path),
            normalized_path=norm_key,
        )

    # 2. Structural GUI bundle / known Desktop-only EXE check for .exe CLI candidates
    ext = path.suffix.lower()
    if defn is not None and ext == '.exe':
        desk_exes = {e.lower() for e in _agent_expected_desktop_exes(defn)}
        cli_exes = {e.lower() for e in (getattr(defn, 'cli_exe_names', ()) or ())}
        exe_low = path.name.lower()
        if exe_low in desk_exes and exe_low not in cli_exes:
            return ValidationOutcome(
                ok=False,
                validation_status='channel_mismatch',
                error_code='CHANNEL_MISMATCH',
                error_message=f'渠道类型不匹配：{path.name} 是 {display_name} 的桌面端 GUI 程序，不能认证为 CLI',
                confidence='low',
                expected_product=display_name,
                detected_product=path.name,
                path=str(path),
                normalized_path=norm_key,
            )
        if has_desktop_bundle_structure(path) and exe_low not in cli_exes:
            return ValidationOutcome(
                ok=False,
                validation_status='channel_mismatch',
                error_code='CHANNEL_MISMATCH',
                error_message=f'渠道类型不匹配：{path.name} 位于桌面应用打包目录中且无 CLI 入口证据',
                confidence='low',
                expected_product=display_name,
                detected_product=path.name,
                path=str(path),
                normalized_path=norm_key,
            )

    if is_installer_or_uninstaller_name(path):
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'不能将安装程序、卸载程序或更新器（{path.name}）指定为 CLI',
            confidence='low',
            expected_product=display_name,
            path=str(path),
            normalized_path=norm_key,
        )

    # 3. Core CLI extension, PE header, read-only shim/script inspection, and runtime dependency check
    insp = inspect_cli_script(path, which_fn=which_fn)
    if not insp.is_valid_script:
        reason = insp.reason or 'invalid_cli_script'
        if reason.startswith('unsupported_extension:'):
            return ValidationOutcome(
                ok=False,
                validation_status='invalid_file_type',
                error_code='INVALID_FILE_TYPE',
                error_message=f'不支持的 CLI 文件类型（{ext}）：{path.name}',
                confidence='low',
                expected_product=display_name,
                path=str(path),
                normalized_path=norm_key,
                entry_type=insp.entry_type,
                target_exists=False,
            )
        if reason.startswith('broken_shim_target:'):
            return ValidationOutcome(
                ok=False,
                validation_status='path_invalid',
                error_code='CLI_SHIM_TARGET_MISSING',
                error_message=f'CLI 启动脚本指向的目标文件已不存在：{reason.split(":", 1)[1]}',
                confidence='low',
                expected_product=display_name,
                path=str(path),
                normalized_path=norm_key,
                entry_type=insp.entry_type,
                resolved_target=insp.target_rel,
                target_exists=False,
            )
        if reason in ('empty_shim', 'unreadable_shim'):
            return ValidationOutcome(
                ok=False,
                validation_status='invalid_executable',
                error_code='INVALID_EXECUTABLE',
                error_message=f'CLI 启动脚本为空或不可读：{path.name}',
                confidence='low',
                expected_product=display_name,
                path=str(path),
                normalized_path=norm_key,
                entry_type=insp.entry_type,
                target_exists=False,
            )
        return ValidationOutcome(
            ok=False,
            validation_status='invalid_executable',
            error_code='INVALID_EXECUTABLE',
            error_message=f'指定的 CLI 文件不是有效的可执行程序或启动脚本：{path}',
            confidence='low',
            expected_product=display_name,
            path=str(path),
            normalized_path=norm_key,
            entry_type=insp.entry_type,
            resolved_target=insp.resolved_target,
            target_exists=insp.target_exists,
        )

    req_rt = insp.runtime_required
    has_rt = insp.runtime_available
    resolved_target_path = Path(insp.resolved_target) if insp.resolved_target else path

    # 4. Unified product identity check (for .exe, shim targets, npm packages, and script filenames)
    pe = PEVersionInfo()
    if ext == '.exe':
        pe = pe_reader(path)
    elif resolved_target_path.suffix.lower() == '.exe' and resolved_target_path.is_file():
        pe = pe_reader(resolved_target_path)

    if defn is not None:
        aid = str(getattr(defn, 'agent_id', '') or '').strip().lower()
        meta_blob = ' '.join(
            x for x in (pe.product_name, pe.company_name, pe.file_description, pe.original_filename) if x
        ).lower()
        excludes = tuple(e.lower() for e in (getattr(defn, 'exclude_keywords', ()) or ()) if e)
        pkg_blob = ' '.join(insp.package_hints).lower()

        if excludes:
            for bad in excludes:
                if (meta_blob and bad in meta_blob) or (pkg_blob and bad in pkg_blob):
                    detected = pe.product_name or pe.file_description or (insp.package_hints[0] if insp.package_hints else path.name)
                    return ValidationOutcome(
                        ok=False,
                        validation_status='identity_mismatch',
                        error_code='IDENTITY_MISMATCH',
                        error_message=f'产品身份不匹配：目标 CLI 为 {display_name}，实际程序为 {detected}',
                        confidence='low',
                        pe_info=pe,
                        expected_product=display_name,
                        detected_product=detected,
                        path=str(path),
                        normalized_path=norm_key,
                        entry_type=insp.entry_type,
                        resolved_target=str(resolved_target_path),
                        target_exists=insp.target_exists,
                    )

        own_stems, own_pkgs = _own_cli_tokens_for_defn(defn)
        kw_list = _agent_identity_keywords(defn)
        stem_to_agents, pkg_to_agents, display_by_id = _cli_identity_index()

        # Check explicit PE mismatch on .exe or shim-target .exe
        if pe.is_pe and meta_blob and kw_list and (pe.product_name or pe.company_name):
            cli_names = {*(f'{s}.exe' for s in own_stems), *(e.lower() for e in (getattr(defn, 'cli_exe_names', ()) or ()))}
            if not any(k in meta_blob for k in kw_list) and resolved_target_path.name.lower() not in cli_names:
                detected = pe.product_name or pe.company_name
                return ValidationOutcome(
                    ok=False,
                    validation_status='identity_mismatch',
                    error_code='IDENTITY_MISMATCH',
                    error_message=f'产品身份不匹配：目标 CLI 为 {display_name}，实际程序为 {detected}',
                    confidence='low',
                    pe_info=pe,
                    expected_product=display_name,
                    detected_product=detected,
                    path=str(path),
                    normalized_path=norm_key,
                    entry_type=insp.entry_type,
                    resolved_target=str(resolved_target_path),
                    target_exists=insp.target_exists,
                )

        # Check if this path is an explicitly declared bundled CLI inside the product's own installation tree
        # (e.g., WorkBuddy / WorkBuddy AI bundling cli/bin/codebuddy inside WorkBuddy/versions/*/resources/app.asar.unpacked).
        bundled_patterns = tuple(getattr(defn, 'bundled_cli_patterns', ()) or ())
        bundled_matches_self = False
        if bundled_patterns:
            import fnmatch as _fnmatch
            path_posix = str(path).replace('\\', '/').lower()
            desk_exes = tuple(getattr(defn, 'desktop_exe_names', ()) or ())
            for pat in bundled_patterns:
                pat_low = str(pat).replace('\\', '/').strip('/').lower()
                if not pat_low:
                    continue
                if _fnmatch.fnmatch(path_posix, f'*/{pat_low}') or path_posix.endswith(f'/{pat_low}'):
                    pat_depth = len(pat_low.split('/'))
                    try:
                        bundle_root = path.parents[pat_depth - 1]
                    except IndexError:
                        continue
                    root_low = str(bundle_root).replace('\\', '/').lower()
                    if excludes and any(bad in root_low for bad in excludes):
                        continue
                    has_host_exe = any((bundle_root / de).is_file() for de in desk_exes)
                    root_name_low = bundle_root.name.lower()
                    root_matches_kw = bool(kw_list and any(k in root_name_low for k in kw_list))
                    if has_host_exe or root_matches_kw:
                        bundled_matches_self = True
                        break

        # Check package_hints (strongest cross-product signal for npm/pnpm/yarn shims)
        pkg_matches_self = bundled_matches_self or any(
            (h in own_pkgs) or any(ok in h for ok in own_pkgs if len(ok) >= 3)
            for h in insp.package_hints
        )
        if insp.package_hints and not pkg_matches_self:
            for hint in insp.package_hints:
                other_aids = {a for a in pkg_to_agents.get(hint, set()) if a != aid}
                if other_aids:
                    other_id = sorted(other_aids)[0]
                    detected = display_by_id.get(other_id, other_id)
                    return ValidationOutcome(
                        ok=False,
                        validation_status='identity_mismatch',
                        error_code='IDENTITY_MISMATCH',
                        error_message=f'产品身份不匹配：目标 CLI 为 {display_name}，实际启动包为 {detected}（{hint}）',
                        confidence='low',
                        pe_info=pe,
                        expected_product=display_name,
                        detected_product=detected,
                        path=str(path),
                        normalized_path=norm_key,
                        entry_type=insp.entry_type,
                        resolved_target=str(resolved_target_path),
                        target_exists=insp.target_exists,
                    )

        # P0-02: Actual target / delegated target / package / PE metadata take strict precedence over outer filename!
        pe_matches_self = bool(pe.is_pe and meta_blob and kw_list and any(k in meta_blob for k in kw_list))

        def _stem_hits_self(st: str) -> bool:
            if not st or st in _GENERIC_ENTRY_STEMS:
                return False
            return (
                (st in own_stems or st in own_pkgs)
                or any(tok in own_stems for tok in re.split(r'[_\-\s.]+', st) if len(tok) >= 3)
            )

        # Collect concrete target/delegation stems.
        # For compound launches (insp.identity_targets set), use ONLY the actual main entry targets
        # — NEVER the runtime host EXE (e.g. DSH Tauri.exe) or preload CJS helpers!
        target_stems: list[str] = []
        if insp.identity_targets:
            for it in insp.identity_targets:
                its = Path(it).stem.lower()
                if its and its not in _GENERIC_ENTRY_STEMS and its not in target_stems:
                    target_stems.append(its)
        elif insp.has_delegation or resolved_target_path != path:
            for dp in insp.delegated_paths:
                ds = Path(dp).stem.lower()
                if ds and ds not in _GENERIC_ENTRY_STEMS and ds not in target_stems:
                    target_stems.append(ds)
            if resolved_target_path != path:
                ts = resolved_target_path.stem.lower()
                if ts and ts not in _GENERIC_ENTRY_STEMS and ts not in target_stems:
                    target_stems.append(ts)
            for cmd_st in insp.delegated_commands:
                cs = str(cmd_st or '').strip().lower()
                if cs and cs not in _GENERIC_ENTRY_STEMS and cs not in target_stems:
                    target_stems.append(cs)

        has_delegation = bool(insp.has_delegation or resolved_target_path != path)
        target_matches_self = any(_stem_hits_self(s) for s in target_stems)

        # 1) If delegated/target stems explicitly belong to another product, ALWAYS reject even if outer name matches!
        if has_delegation and not pkg_matches_self and not pe_matches_self and not target_matches_self:
            for st in target_stems:
                other_aids = {a for a in stem_to_agents.get(st, set()) if a != aid}
                if other_aids:
                    other_id = sorted(other_aids)[0]
                    detected = display_by_id.get(other_id, other_id)
                    return ValidationOutcome(
                        ok=False,
                        validation_status='identity_mismatch',
                        error_code='IDENTITY_MISMATCH',
                        error_message=f'产品身份不匹配：目标 CLI 为 {display_name}，实际转调目标为 {detected}（{st}）',
                        confidence='low',
                        pe_info=pe,
                        expected_product=display_name,
                        detected_product=detected,
                        path=str(path),
                        normalized_path=norm_key,
                        entry_type=insp.entry_type,
                        resolved_target=str(resolved_target_path),
                        target_exists=insp.target_exists,
                    )

        # 2) Outer filename stem only counts when there is NO unknown/external delegation overriding it
        outer_stem = path.stem.lower()
        outer_matches_self = _stem_hits_self(outer_stem)
        if has_delegation:
            # A wrapper that delegates to a generic/unknown target cannot become verified via outer filename alone!
            stem_matches_self = target_matches_self
        else:
            stem_matches_self = outer_matches_self

        if not pkg_matches_self and not pe_matches_self and not stem_matches_self:
            check_stems = target_stems if has_delegation else [outer_stem]
            for st in check_stems:
                if st in _GENERIC_ENTRY_STEMS:
                    continue
                other_aids = {a for a in stem_to_agents.get(st, set()) if a != aid}
                if other_aids:
                    other_id = sorted(other_aids)[0]
                    detected = display_by_id.get(other_id, other_id)
                    return ValidationOutcome(
                        ok=False,
                        validation_status='identity_mismatch',
                        error_code='IDENTITY_MISMATCH',
                        error_message=f'产品身份不匹配：目标 CLI 为 {display_name}，实际程序为 {detected}（{path.name}）',
                        confidence='low',
                        pe_info=pe,
                        expected_product=display_name,
                        detected_product=detected,
                        path=str(path),
                        normalized_path=norm_key,
                        entry_type=insp.entry_type,
                        resolved_target=str(resolved_target_path),
                        target_exists=insp.target_exists,
                    )

        # Positive identity confirmation vs unverified custom wrapper
        identity_confirmed = pkg_matches_self or stem_matches_self or pe_matches_self
        if not identity_confirmed:
            if not allow_confirmed:
                return ValidationOutcome(
                    ok=False,
                    validation_status='pending_confirmation',
                    error_code='PENDING_CONFIRMATION',
                    error_message=f'文件 {path.name} 是有效的 CLI 脚本或程序，但无法确认属于 {display_name}，需确认后作为未验证入口使用',
                    confidence='low',
                    verified=False,
                    requires_confirmation=True,
                    pe_info=pe,
                    expected_product=display_name,
                    detected_product=pe.product_name or path.name,
                    runtime_required=req_rt,
                    runtime_available=has_rt,
                    path=str(path),
                    normalized_path=norm_key,
                    entry_type=insp.entry_type,
                    resolved_target=str(resolved_target_path),
                    target_exists=insp.target_exists,
                )
            unverified_status = 'missing_runtime' if not has_rt else 'valid_unverified'
            return ValidationOutcome(
                ok=True,
                validation_status=unverified_status,
                confidence='low',
                verified=False,
                pe_info=pe,
                expected_product=display_name,
                detected_product=pe.product_name or path.name,
                runtime_required=req_rt,
                runtime_available=has_rt,
                path=str(path),
                normalized_path=norm_key,
                entry_type=insp.entry_type,
                resolved_target=str(resolved_target_path),
                target_exists=insp.target_exists,
            )

    status = 'missing_runtime' if not has_rt else 'verified'
    conf = 'high' if (has_rt and (defn is None or ext in ('.cmd', '.bat', '.ps1', '.js', '.cjs', '.mjs', '.py', '') or pe.is_pe)) else 'medium'
    return ValidationOutcome(
        ok=True,
        validation_status=status,
        confidence=conf,
        verified=(status == 'verified' and conf == 'high'),
        pe_info=pe,
        expected_product=display_name,
        detected_product=pe.product_name or path.name,
        runtime_required=req_rt,
        runtime_available=has_rt,
        path=str(path),
        normalized_path=norm_key,
        entry_type=insp.entry_type,
        resolved_target=str(resolved_target_path),
        target_exists=insp.target_exists,
    )


def validate_manual_path(
    agent_id: str,
    channel: str,
    path: Path,
    *,
    defn: Any = None,
    desktop_paths: set[str] | None = None,
    pe_reader: Callable[[Path], PEVersionInfo] = read_pe_version_info,
    which_fn: Callable[[str], str | None] = shutil.which,
    allow_confirmed: bool = False,
    manual_cli_keys: set[str] | None = None,
) -> ValidationOutcome:
    """Unified entry point for validating manual Desktop or CLI paths."""
    ch = str(channel or '').strip().lower()
    if defn is None and agent_id:
        try:
            from .catalog import catalog_by_id
            defn = catalog_by_id().get(str(agent_id).strip().lower())
        except Exception:
            defn = None
    if ch == 'desktop':
        return validate_desktop_candidate(
            path,
            defn,
            pe_reader=pe_reader,
            allow_confirmed=allow_confirmed,
            manual_cli_keys=manual_cli_keys,
        )
    if ch == 'cli':
        return validate_cli_candidate(
            path,
            defn,
            desktop_paths=desktop_paths,
            pe_reader=pe_reader,
            which_fn=which_fn,
            allow_confirmed=allow_confirmed,
        )
    return ValidationOutcome(
        ok=False,
        validation_status='path_invalid',
        error_code='MANUAL_PATH_INVALID',
        error_message=f'无效的渠道类型：{channel}',
        confidence='low',
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open('rb') as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b''):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ''


def compute_manual_identity_fingerprint(
    agent_id: str,
    channel: str,
    path: Path,
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> tuple[str, str]:
    """Compute a deterministic local identity fingerprint bound to agent, channel, path, file bytes, and delegation chain."""
    aid = str(agent_id or '').strip().lower()
    ch = str(channel or '').strip().lower()
    norm_key = canonical_path_key(path)
    entry_hash = _sha256_file(path) if path.is_file() else ''
    parts: list[str] = [f'v1|{aid}|{ch}|{norm_key}|{entry_hash}']
    if ch == 'cli' and path.is_file():
        insp = inspect_cli_script(path, which_fn=which_fn)
        parts.append(f'type={insp.entry_type}')
        seen_dp: set[str] = set()
        for raw_dp in (*insp.delegated_paths, insp.resolved_target):
            if not raw_dp:
                continue
            dp = Path(raw_dp)
            dp_key = canonical_path_key(dp)
            if not dp_key or dp_key == norm_key or dp_key in seen_dp:
                continue
            seen_dp.add(dp_key)
            dp_hash = _sha256_file(dp) if dp.is_file() else 'MISSING'
            parts.append(f'del={dp_key}:{dp_hash}')
        if insp.delegated_commands:
            parts.append('cmds=' + ','.join(insp.delegated_commands))
    digest = hashlib.sha256('\n'.join(parts).encode('utf-8')).hexdigest()
    return norm_key, f'sha256:{digest}'


def manual_confirmation_matches(
    cfg: Any,
    agent_id: str,
    channel: str,
    path: Path,
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> bool:
    """Return True ONLY when cfg holds an explicit user confirmation matching this exact target identity."""
    if cfg is None or not path.is_file():
        return False
    confirmations = getattr(cfg, 'manual_confirmations', None)
    if not isinstance(confirmations, dict):
        return False
    key = f'{str(agent_id or "").strip().lower()}:{str(channel or "").strip().lower()}'
    rec = confirmations.get(key)
    if not isinstance(rec, dict):
        return False
    expected_norm = str(rec.get('normalizedPath') or '').strip()
    expected_fp = str(rec.get('fingerprint') or '').strip()
    if not expected_norm or not expected_fp:
        return False
    cur_norm, cur_fp = compute_manual_identity_fingerprint(agent_id, channel, path, which_fn=which_fn)
    return cur_norm == expected_norm and cur_fp == expected_fp
