"""Curated product marks; installation signals never come from the artwork itself."""
from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import zlib
from functools import lru_cache

LIBRARY = Path(__file__).resolve().parent/'app/assets/agent-icons'
CATALOG = json.loads((LIBRARY/'catalog.json').read_text('utf8'))
PACKAGES = {'codex': 'OpenAI.Codex_2p2nqsd0c76g0', 'claude': 'Claude_pzs8sxrjxfjjc'}


def packaged(family):
    if os.name != 'nt':
        return False
    try:
        count, length = ctypes.c_uint(), ctypes.c_uint()
        status = ctypes.windll.kernel32.GetPackagesByPackageFamily(
            family, ctypes.byref(count), None, ctypes.byref(length), None)
        return status in (0, 122) and count.value > 0
    except (AttributeError, OSError):
        return False


def locations(core):
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData/Local')
    roaming = Path(os.environ.get('APPDATA') or Path.home()/'AppData/Roaming')
    programs = local/'Programs'
    home = Path.home()
    try:
        import agent_registry as _ar
        uninstall_entries = _ar._scan_windows_uninstall_entries()
    except Exception:
        _ar = None
        uninstall_entries = []

    def _with_registry(paths, display_names, exe_names):
        items = list(paths)
        if _ar is not None and not any(Path(p).is_file() for p in items):
            found = _ar.find_installed_exe(
                display_names=display_names,
                exe_names=exe_names,
                uninstall_entries=uninstall_entries,
            )
            if found is not None and found not in items:
                items.append(found)
        return items

    phanthy_desks = _with_registry(
        [programs/'PhanthyWork/PhanthyWork.exe', Path(os.environ.get('AGENT_BENCH_PHANTHY_EXE') or Path(os.getenv('ProgramFiles') or programs)/'PhanthyWork/PhanthyWork.exe')],
        ('PhanthyWork', 'Phanthy Work'),
        ('PhanthyWork.exe',),
    )
    minimax_desks = _with_registry(
        [programs/'MiniMax Code/MiniMax Code.exe', Path(os.environ.get('AGENT_BENCH_MINIMAX_EXE') or programs/'MiniMaxCode/MiniMax Code.exe')],
        ('MiniMax Code', 'MiniMaxCode'),
        ('MiniMax Code.exe',),
    )
    desktop = {
        'codex': [programs/'Codex/Codex.exe', programs/'OpenAI/Codex/Codex.exe'],
        'claude': [local/'AnthropicClaude/claude.exe', programs/'Claude/Claude.exe'],
        'antigravity': [programs/'antigravity/Antigravity.exe'],
        'qoder': [core.QODER_EXE, programs/'Qoder/Qoder.exe'],
        'codebuddy': [programs/'CodeBuddy/CodeBuddy.exe',programs/'CodeBuddy CN/CodeBuddy CN.exe'],
        'workbuddy': [core.WORKBUDDY_EXE,programs/'WorkBuddy/WorkBuddy.exe'],
        'workbuddy-ai': [core.WORKBUDDY_AI_EXE,programs/'WorkBuddyAI/WorkBuddyAI.exe'],
        'pi': [core.pi_program(),programs/'Pi Agent Desktop/Pi Agent Desktop.exe'],
        'opencode': [programs/'ai.opencode.desktop/OpenCode.exe'],
        'dsh': [core.DSH_EXE,programs/'DSH Desktop/DSH Desktop.exe'],
        'zcode': [core.ZCODE_EXE,programs/'ZCode/ZCode.exe'],
        'trae-cn': [programs/'Trae CN/Trae CN.exe'],
        'ollama': [programs/'Ollama/ollama app.exe'],
        'kimi': _with_registry([programs/'Kimi Code/Kimi Code.exe'], ('Kimi Code',), ('Kimi Code.exe',)),
        'gemini': _with_registry([local/'Google/Gemini/Gemini.exe'], ('Gemini',), ('Gemini.exe',)),
        'cursor': _with_registry([programs/'cursor/Cursor.exe'], ('Cursor',), ('Cursor.exe',)),
        'step': _with_registry([programs/'StepCode/StepCode.exe'], ('StepCode',), ('StepCode.exe',)),
        'minimax': minimax_desks,
        'phanthy': phanthy_desks,
        'dsh-tauri': _with_registry([local/'Deepseek Harness Desktop/deepseek-harness-desktop.exe'], ('DSH Tauri', 'Deepseek Harness Desktop'), ('deepseek-harness-desktop.exe',)),
        'doubao': _with_registry([local/'Doubao/Application/Doubao.exe'], ('豆包', 'Doubao'), ('Doubao.exe',)),
        'goose': _with_registry([programs/'Goose/Goose.exe'], ('Goose',), ('Goose.exe',)),
        'windsurf': _with_registry([programs/'Windsurf/Windsurf.exe'], ('Windsurf',), ('Windsurf.exe',)),
        'kiro': _with_registry([programs/'Kiro/Kiro.exe'], ('Kiro',), ('Kiro.exe',)),
    }
    # Do not use bench_core.paths(key) as a CLI check: for many keys it
    # returns a desktop GUI executable even when no command is installed.
    cli = {
        'codex':[programs/'OpenAI/Codex/bin/codex.exe'],
        'claude':[home/'.local/bin/claude.exe',roaming/'npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe'],
        'codebuddy':[local/'codebuddy/bin/codebuddy.exe'],
        'antigravity':[local/'agy/bin/agy.exe'],
        'opencode':[programs/'ai.opencode.desktop/resources/opencode-cli.exe',home/'.opencode/bin/opencode.exe'],
        'trae-cn':[programs/'TraeCLI/bin/traecli.cmd'],
        'ollama':[programs/'Ollama/ollama.exe'],
        'dsh':[local/'deepseek-harness/bin/dsh.cmd'],
        'dsh-tui':[roaming/'npm/dsh-tui.cmd'],
        'zcode':[p.parent/'resources/glm/zcode.cjs' for p in desktop['zcode']],
        'kimi':[home/'.kimi-code/bin/kimi.exe'],
        'step':[home/'.stepcode/bin/step.exe'],
        'minimax':[roaming/'npm/mcode.cmd', home/'.local/bin/mcode.exe'],
        'phanthy':[home/'.bun/bin/phanthy-codeo.exe', *[p.parent/'phanthy-codeo.exe' for p in phanthy_desks]],
        'qwen':[roaming/'npm/qwen.cmd'],
        'goose':[home/'.local/bin/goose.exe'],
        'cline':[roaming/'npm/cline.cmd'],
        'amp':[roaming/'npm/amp.cmd'],
        'copilot':[roaming/'npm/copilot.cmd'],
        'kiro':[home/'.local/bin/kiro-cli.exe'],
        'openclaw':[roaming/'npm/openclaw.cmd'],
    }
    return desktop,cli


def detect(core):
    try:
        import agent_registry as _ar
        unified = _ar.get_unified_result()
        if unified is not None and getattr(unified, 'installations', None):
            out = {}
            for key, inst in unified.installations.items():
                if key in CATALOG and (inst.has_desktop or inst.has_cli):
                    out[key] = (bool(inst.has_desktop), bool(inst.has_cli))
            return out
    except Exception:
        pass
    desks, commands = locations(core)
    try:
        import agent_registry as _ar
        search_path = _ar.effective_search_path()
        manuals = _ar.load_manual_cli_paths()
        running_exes = _ar.running_process_executables()
        which_fn = lambda cmd, _p=search_path: shutil.which(cmd, path=_p)
        return scan(desks, commands, which_fn, packaged, manual_paths=manuals, running_exes=running_exes)
    except Exception:
        return scan(desks, commands, shutil.which, packaged)


def scan(desks, commands, which, package, *, manual_paths=None, running_exes=None):
    """Installation-only file checks. Never run a client or inspect its data."""
    result = {}
    manuals = manual_paths or {}
    running = running_exes or {}
    for key, meta in CATALOG.items():
        roots = desks.get(key, ())
        installed = any(p.is_file() for p in roots)
        if not installed and key in PACKAGES:
            installed = package(PACKAGES[key])
        candidates = list(commands.get(key, ()))
        manual_raw = manuals.get(key)
        if manual_raw:
            candidates.insert(0, Path(os.path.expandvars(manual_raw)))
        for name in meta['commands']:
            found = which(name)
            if found:
                candidates.append(Path(found))
            if running:
                low = name.lower()
                for proc_name in (low, low + '.exe' if not low.endswith('.exe') else low):
                    if proc_name in running:
                        candidates.append(running[proc_name])
        cli = any(p.is_file() and p not in roots for p in candidates)
        if installed:  # Recognize the CLI actually bundled with an installed client.
            for exe in roots:
                if cli or not exe.is_file():
                    continue
                if key in ('workbuddy','workbuddy-ai'):
                    cli = any(p.is_file() for p in exe.parent.glob(
                        'versions/*/resources/app.asar.unpacked/cli/bin/codebuddy'))
                elif key == 'opencode':
                    cli = (exe.parent/'resources/opencode-cli.exe').is_file()
        if installed or cli:
            result[key] = (installed,cli)
    return result


def synthetic(models):
    """Capture fixtures are independent of the developer's installed products."""
    return {key: ('desktop' in m.get('kind','').lower(), 'cli' in m.get('kind','').lower())
            for key,m in models.items() if key in CATALOG and m.get('installed')}


@lru_cache(maxsize=64)
def asset(key, channel):
    if key not in CATALOG or channel not in ('desktop','cli'):
        return None
    spec = CATALOG[key][channel]
    if spec.get('fallback')=='desktop':
        spec=CATALOG[key]['desktop']
    try:
        raw=(LIBRARY/spec['file']).read_bytes()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest()!=spec['sha256']:
        return None
    return raw


_PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
_LNK_WIN_PATH_RE = re.compile(r'([A-Za-z]:\\[^\x00"*?<>|\r\n]{2,220}\.(?:ico|exe))', re.IGNORECASE)


def _encode_rgba_png(width, height, rgba_bytes):
    try:
        from PIL import Image
        img = Image.frombytes('RGBA', (width, height), rgba_bytes)
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        return buf.getvalue()
    except Exception:
        pass
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(rgba_bytes[y * stride:(y + 1) * stride])

    def _chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    return _PNG_MAGIC + _chunk(b'IHDR', ihdr) + _chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + _chunk(b'IEND', b'')


def _extract_windows_exe_icon_png(path_str):
    if os.name != 'nt':
        return None
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        user32.PrivateExtractIconsW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_uint32, ctypes.c_uint32,
        ]
        user32.PrivateExtractIconsW.restype = ctypes.c_uint32
        user32.GetIconInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.GetIconInfo.restype = ctypes.c_int
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        user32.DestroyIcon.restype = ctypes.c_int
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.GetDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.GetObjectW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        gdi32.GetObjectW.restype = ctypes.c_int
        gdi32.GetDIBits.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ]
        gdi32.GetDIBits.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteObject.restype = ctypes.c_int

        class ICONINFO(ctypes.Structure):
            _fields_ = [
                ('fIcon', ctypes.c_int), ('xHotspot', ctypes.c_uint32), ('yHotspot', ctypes.c_uint32),
                ('hbmMask', ctypes.c_void_p), ('hbmColor', ctypes.c_void_p),
            ]

        class BITMAP(ctypes.Structure):
            _fields_ = [
                ('bmType', ctypes.c_long), ('bmWidth', ctypes.c_long), ('bmHeight', ctypes.c_long),
                ('bmWidthBytes', ctypes.c_long), ('bmPlanes', ctypes.c_ushort), ('bmBitsPixel', ctypes.c_ushort),
                ('bmBits', ctypes.c_void_p),
            ]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ('biSize', ctypes.c_uint32), ('biWidth', ctypes.c_long), ('biHeight', ctypes.c_long),
                ('biPlanes', ctypes.c_ushort), ('biBitCount', ctypes.c_ushort), ('biCompression', ctypes.c_uint32),
                ('biSizeImage', ctypes.c_uint32), ('biXPelsPerMeter', ctypes.c_long), ('biYPelsPerMeter', ctypes.c_long),
                ('biClrUsed', ctypes.c_uint32), ('biClrImportant', ctypes.c_uint32),
            ]

        hicon = ctypes.c_void_p()
        icon_id = ctypes.c_uint32()
        for size in (256, 128, 64, 48, 32):
            count = user32.PrivateExtractIconsW(
                path_str, 0, size, size, ctypes.byref(hicon), ctypes.byref(icon_id), 1, 0)
            if count > 0 and hicon.value:
                break
        if not hicon.value:
            return None
        ii = ICONINFO()
        try:
            if not user32.GetIconInfo(hicon, ctypes.byref(ii)) or not ii.hbmColor:
                return None
            bmp = BITMAP()
            if not gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(bmp), ctypes.byref(bmp)):
                return None
            w, h = int(bmp.bmWidth), abs(int(bmp.bmHeight))
            if w <= 0 or h <= 0 or w > 512 or h > 512:
                return None
            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0
            bgra = ctypes.create_string_buffer(w * h * 4)
            hdc = user32.GetDC(None)
            try:
                rows = gdi32.GetDIBits(hdc, ii.hbmColor, 0, h, bgra, ctypes.byref(bmi), 0)
                if rows <= 0:
                    return None
                raw_bgra = bytearray(bgra.raw)
                has_alpha = any(raw_bgra[i] != 0 for i in range(3, len(raw_bgra), 4))
                if not has_alpha and ii.hbmMask:
                    mask_buf = ctypes.create_string_buffer(w * h * 4)
                    if gdi32.GetDIBits(hdc, ii.hbmMask, 0, h, mask_buf, ctypes.byref(bmi), 0) > 0:
                        mraw = mask_buf.raw
                        for i in range(0, len(raw_bgra), 4):
                            raw_bgra[i + 3] = 0 if mraw[i] > 127 else 255
                    else:
                        for i in range(3, len(raw_bgra), 4):
                            raw_bgra[i] = 255
                rgba = bytearray(len(raw_bgra))
                rgba[0::4] = raw_bgra[2::4]
                rgba[1::4] = raw_bgra[1::4]
                rgba[2::4] = raw_bgra[0::4]
                rgba[3::4] = raw_bgra[3::4]
                return _encode_rgba_png(w, h, bytes(rgba))
            finally:
                if hdc:
                    user32.ReleaseDC(None, hdc)
        finally:
            if ii.hbmColor:
                gdi32.DeleteObject(ii.hbmColor)
            if ii.hbmMask:
                gdi32.DeleteObject(ii.hbmMask)
            user32.DestroyIcon(hicon)
    except Exception:
        return None


@lru_cache(maxsize=64)
def extract_local_icon_png(path_str):
    """Extract a PNG icon from a local .png, .ico, .exe, or .dll file without running any subprocess."""
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_file():
        return None
    ext = p.suffix.lower()
    try:
        if ext == '.png':
            raw = p.read_bytes()
            return raw if raw.startswith(_PNG_MAGIC) else None
        if ext == '.ico':
            from PIL import Image
            with Image.open(p) as im:
                im = im.convert('RGBA')
                buf = io.BytesIO()
                im.save(buf, format='PNG')
                return buf.getvalue()
        if ext in ('.exe', '.dll'):
            return _extract_windows_exe_icon_png(str(p))
    except Exception:
        return None
    return None


def _parse_lnk_icon_candidates(lnk_path):
    """Pure-Python read-only scan of a Windows .lnk shortcut for .ico / .exe icon targets."""
    try:
        raw = Path(lnk_path).read_bytes()[:65536]
    except OSError:
        return []
    icos, exes = [], []
    for text in (raw.decode('utf-16-le', errors='ignore'), raw.decode('latin-1', errors='ignore')):
        for m in _LNK_WIN_PATH_RE.finditer(text):
            cand_str = os.path.expandvars(m.group(1).strip())
            try:
                cand = Path(cand_str)
                if not cand.is_file():
                    continue
            except OSError:
                continue
            bucket = icos if cand.suffix.lower() == '.ico' else exes
            if cand not in bucket:
                bucket.append(cand)
    return icos + exes


def _shortcut_dirs():
    if os.name != 'nt':
        return ()
    home = Path.home()
    roaming = Path(os.environ.get('APPDATA') or home / 'AppData/Roaming')
    program_data = Path(os.environ.get('ProgramData') or r'C:\ProgramData')
    public = Path(os.environ.get('PUBLIC') or (Path(os.environ.get('SystemDrive', 'C:') + '\\') / 'Users' / 'Public'))
    return (
        home / 'Desktop',
        public / 'Desktop',
        roaming / 'Microsoft/Windows/Start Menu/Programs',
        program_data / 'Microsoft/Windows/Start Menu/Programs',
    )


def _find_local_icon_source(key, spec, uninstall_entries=None):
    """Locate the best local icon source (.ico/.exe) from spec paths, Uninstall DisplayIcon, or .lnk shortcuts."""
    desk_exe = getattr(spec, 'desktop_exe', None)
    if desk_exe and Path(desk_exe).is_file():
        return Path(desk_exe)
    names = [str(getattr(spec, 'label', '') or ''), str(key or '')] + list(getattr(spec, 'aliases', ()) or ())
    wanted = tuple(dict.fromkeys(n.strip().lower() for n in names if n and n.strip()))
    if uninstall_entries:
        try:
            import agent_registry as _ar
            for rec in uninstall_entries:
                dn = rec.get('DisplayName', '').lower()
                if not any(dn == w or dn.startswith(w + ' ') or w in dn for w in wanted):
                    continue
                icon_p = _ar._clean_registry_path(rec.get('DisplayIcon', ''))
                if icon_p and icon_p.suffix.lower() in ('.ico', '.exe', '.png') and icon_p.is_file():
                    return icon_p
        except Exception:
            pass
    for root in _shortcut_dirs():
        if not root.is_dir():
            continue
        try:
            lnks = list(root.glob('*.lnk')) + list(root.glob('*/*.lnk'))
        except OSError:
            continue
        for lnk in lnks:
            stem = lnk.stem.lower()
            if any(stem == w or stem.startswith(w + ' ') or w in stem for w in wanted):
                cands = _parse_lnk_icon_candidates(lnk)
                if cands:
                    return cands[0]
    cli_exe = getattr(spec, 'cli_exe', None)
    if cli_exe and Path(cli_exe).suffix.lower() == '.exe' and Path(cli_exe).is_file():
        return Path(cli_exe)
    return None


_DARK_BADGE_KEYS = frozenset({'yan-agent'})


def _polish_dark_badge_png(png_bytes, bg_rgb=(0, 0, 0), size=256):
    """Composite an extracted icon onto a crisp anti-aliased black rounded-square badge."""
    if not png_bytes:
        return png_bytes
    try:
        from collections import deque
        from PIL import Image, ImageDraw
        with Image.open(io.BytesIO(png_bytes)) as src:
            im = src.convert('RGBA')
        w, h = im.size
        if w <= 0 or h <= 0:
            return png_bytes
        px = im.load()

        # Check whether the icon has an opaque light/white outer background.
        border_pts = (
            [(x, 0) for x in range(w)] + [(x, h - 1) for x in range(w)]
            + [(0, y) for y in range(1, h - 1)] + [(w - 1, y) for y in range(1, h - 1)]
        )
        light_border = [
            pt for pt in border_pts
            if px[pt][3] > 200 and px[pt][0] >= 220 and px[pt][1] >= 220 and px[pt][2] >= 220
            and (max(px[pt][:3]) - min(px[pt][:3])) <= 28
        ]
        if border_pts and len(light_border) / len(border_pts) >= 0.55:
            visited = bytearray(w * h)
            q = deque()
            for x, y in light_border:
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))
            while q:
                cx, cy = q.popleft()
                r, g, b, a = px[cx, cy]
                px[cx, cy] = (r, g, b, 0)
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < w and 0 <= ny < h:
                        nidx = ny * w + nx
                        if not visited[nidx]:
                            nr, ng, nb, na = px[nx, ny]
                            if na < 32 or (nr >= 210 and ng >= 210 and nb >= 210 and (max(nr, ng, nb) - min(nr, ng, nb)) <= 32):
                                visited[nidx] = 1
                                q.append((nx, ny))
            # If the remaining foreground is dark monochrome (e.g. black glyph on white), invert to crisp white.
            lum_sum, sat_sum, fg_cnt = 0.0, 0.0, 0
            for y in range(h):
                for x in range(w):
                    r, g, b, a = px[x, y]
                    if a >= 64:
                        lum_sum += 0.299 * r + 0.587 * g + 0.114 * b
                        sat_sum += max(r, g, b) - min(r, g, b)
                        fg_cnt += 1
            if fg_cnt > 0 and (lum_sum / fg_cnt) < 105 and (sat_sum / fg_cnt) < 35:
                for y in range(h):
                    for x in range(w):
                        r, g, b, a = px[x, y]
                        if a > 0:
                            px[x, y] = (255 - r, 255 - g, 255 - b, a)

        bbox = im.getbbox()
        if bbox:
            im = im.crop(bbox)
        fw, fh = im.size
        inner = int(round(size * 0.76))
        scale = min(inner / max(fw, 1), inner / max(fh, 1))
        nw = max(1, int(round(fw * scale)))
        nh = max(1, int(round(fh * scale)))
        fg = im.resize((nw, nh), Image.Resampling.LANCZOS)

        # Build 4x supersampled anti-aliased rounded-square black badge.
        ss = 4
        big = size * ss
        radius = int(round(big * 0.22))
        mask_big = Image.new('L', (big, big), 0)
        ImageDraw.Draw(mask_big).rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, fill=255)
        mask = mask_big.resize((size, size), Image.Resampling.LANCZOS)

        badge = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        fill = Image.new('RGBA', (size, size), (*bg_rgb, 255))
        badge.paste(fill, (0, 0), mask)
        ox = (size - nw) // 2
        oy = (size - nh) // 2
        badge.alpha_composite(fg, (ox, oy))

        out = io.BytesIO()
        badge.save(out, format='PNG')
        return out.getvalue()
    except Exception:
        return png_bytes


class InstalledIcons:
    def __init__(self, detected, extra_specs=None):
        self.entries={}
        self._extra_paths={}
        self._dynamic_pngs={}
        for key,(desktop,cli) in detected.items():
            if key not in CATALOG or not (desktop or cli):
                continue
            meta=CATALOG[key]
            self.entries[key]=dict(desktop=desktop,cli=cli,label=meta['label'],
                aliases=meta['aliases'],distinct='file' in meta['cli'],
                desktopLogo=desktop and bool(asset(key,'desktop')),
                cliLogo=cli and bool(asset(key,'cli')))
        uninstall_entries = None
        for key,spec in (extra_specs or {}).items():
            if key in self.entries or not getattr(spec, 'installed', False):
                continue
            desk_exe=getattr(spec, 'desktop_exe', None)
            cli_exe=getattr(spec, 'cli_exe', None)
            has_desk=bool(getattr(spec, 'has_desktop', False))
            has_cli=bool(getattr(spec, 'has_cli', False))
            has_desk_logo=False
            has_cli_logo=False
            if key in CATALOG:
                has_desk_logo=has_desk and bool(asset(key,'desktop'))
                has_cli_logo=has_cli and bool(asset(key,'cli'))
            if not (has_desk_logo or has_cli_logo):
                if uninstall_entries is None and os.name == 'nt':
                    try:
                        import agent_registry as _ar
                        uninstall_entries = _ar._scan_windows_uninstall_entries()
                    except Exception:
                        uninstall_entries = []
                icon_src = _find_local_icon_source(key, spec, uninstall_entries=uninstall_entries)
                if icon_src is not None:
                    self._extra_paths[key] = icon_src
                    png = extract_local_icon_png(str(icon_src))
                    if png:
                        if key in _DARK_BADGE_KEYS:
                            png = _polish_dark_badge_png(png, bg_rgb=(0, 0, 0))
                        self._dynamic_pngs[key] = png
                        has_desk_logo = has_desk
                        has_cli_logo = has_cli
            self.entries[key]=dict(
                desktop=has_desk,
                cli=has_cli,
                label=getattr(spec, 'label', key),
                aliases=list(getattr(spec, 'aliases', ())),
                distinct=False,
                desktopLogo=has_desk_logo,
                cliLogo=has_cli_logo,
            )

    def read(self,key,channel='auto'):
        item=self.entries.get(key)
        if not item:
            return None
        if channel=='auto':
            channel='desktop' if item['desktopLogo'] else 'cli'
        if channel not in ('desktop','cli') or not item[channel+'Logo']:
            return None
        if key in self._dynamic_pngs:
            return self._dynamic_pngs[key]
        return asset(key,channel)
