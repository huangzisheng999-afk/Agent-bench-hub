"""Official Agent logos, read from each installed CLI's own executable.

The application deliberately ships no copied brand assets: the icon is pulled
from the executable the user already has, cached once per executable version
under ``data/agent-logos`` and downscaled with a single aspect-preserving
LANCZOS step.  Nothing is stretched, cropped or recoloured, so the mark stays
recognisable and sharp at 100 / 125 / 150 % display scaling.

When an Agent is not installed there is no logo to read; ``logo_image``
returns ``None`` and the card draws a neutral monogram tile instead of
inventing a brand mark.
"""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

try:
    from PIL import Image
except Exception:  # pragma: no cover - Pillow is already required by ui_vector
    Image = None

from bench_core import APP_HOME, paths

CACHE_DIR = APP_HOME / 'data' / 'agent-logos'
ICO_SIZES = (256, 128, 64, 48, 32)


class _ICONINFO(ctypes.Structure):
    _fields_ = [('fIcon', ctypes.c_int), ('xHotspot', ctypes.c_ulong),
                ('yHotspot', ctypes.c_ulong), ('hbmMask', ctypes.c_void_p),
                ('hbmColor', ctypes.c_void_p)]


class _BITMAP(ctypes.Structure):
    _fields_ = [('bmType', ctypes.c_long), ('bmWidth', ctypes.c_long),
                ('bmHeight', ctypes.c_long), ('bmWidthBytes', ctypes.c_long),
                ('bmPlanes', ctypes.c_ushort), ('bmBitsPixel', ctypes.c_ushort),
                ('bmBits', ctypes.c_void_p)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', ctypes.c_ulong), ('biWidth', ctypes.c_long),
                ('biHeight', ctypes.c_long), ('biPlanes', ctypes.c_ushort),
                ('biBitCount', ctypes.c_ushort), ('biCompression', ctypes.c_ulong),
                ('biSizeImage', ctypes.c_ulong), ('biXPelsPerMeter', ctypes.c_long),
                ('biYPelsPerMeter', ctypes.c_long), ('biClrUsed', ctypes.c_ulong),
                ('biClrImportant', ctypes.c_ulong)]


def _hicon_to_image(hicon):
    """HICON -> RGBA PIL image through one GetDIBits read (no screen capture)."""
    if Image is None:
        return None
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    info = _ICONINFO()
    if not user32.GetIconInfo(ctypes.c_void_p(hicon), ctypes.byref(info)):
        return None
    try:
        if not info.hbmColor:
            return None
        bitmap = _BITMAP()
        if not gdi32.GetObjectW(ctypes.c_void_p(info.hbmColor),
                                ctypes.sizeof(bitmap), ctypes.byref(bitmap)):
            return None
        width, height = int(bitmap.bmWidth), int(bitmap.bmHeight)
        if width <= 0 or height <= 0:
            return None
        header = _BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        header.biWidth = width
        header.biHeight = -height          # negative: top-down rows
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0           # BI_RGB
        buffer = ctypes.create_string_buffer(width * height * 4)
        hdc = user32.GetDC(None)
        try:
            rows = gdi32.GetDIBits(ctypes.c_void_p(hdc), ctypes.c_void_p(info.hbmColor),
                                   0, height, buffer, ctypes.byref(header), 0)
        finally:
            user32.ReleaseDC(None, ctypes.c_void_p(hdc))
        if rows != height:
            return None
        image = Image.frombuffer('RGBA', (width, height), buffer.raw, 'raw',
                                 'BGRA', 0, 1)
        alpha = image.getchannel('A')
        if alpha.getextrema()[1] == 0:
            # Legacy icons ship an empty alpha channel; the mask is then the
            # only shape information, so treat every pixel as opaque.
            image = image.convert('RGB').convert('RGBA')
        return image
    finally:
        for handle in (info.hbmColor, info.hbmMask):
            if handle:
                gdi32.DeleteObject(ctypes.c_void_p(handle))


def extract_icon(program: Path):
    """Highest-resolution embedded icon of an executable, or ``None``."""
    if Image is None or sys.platform != 'win32' or not program.is_file():
        return None
    user32 = ctypes.windll.user32
    user32.PrivateExtractIconsW.restype = ctypes.c_uint
    for size in ICO_SIZES:
        hicon = ctypes.c_void_p()
        icon_id = ctypes.c_uint()
        count = user32.PrivateExtractIconsW(str(program), 0, size, size,
                                            ctypes.byref(hicon),
                                            ctypes.byref(icon_id), 1, 0)
        if count and hicon.value:
            try:
                image = _hicon_to_image(hicon.value)
            finally:
                user32.DestroyIcon(hicon)
            if image is not None and max(image.size) >= 16:
                return image
    return None


def _cache_key(program: Path) -> str:
    stat = program.stat()
    return f'{int(stat.st_mtime)}-{stat.st_size}'


def logo_path(agent: str):
    """Cached PNG for the Agent's own executable, extracted on first use."""
    program, _ = paths(agent)
    if not program.is_file():
        return None
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        key = _cache_key(program)
        target = CACHE_DIR / f'{agent}-{key}.png'
        if target.is_file():
            return target
        image = extract_icon(program)
        if image is None:
            return None
        image.save(target)
        for stale in CACHE_DIR.glob(f'{agent}-*.png'):
            if stale != target:
                try:
                    stale.unlink()
                except OSError:
                    pass
        return target
    except OSError:
        return None


def _fit_square(image, size: int):
    """Scale into a transparent square, preserving the original aspect ratio."""
    size = max(8, int(size))
    scale = min(size / image.width, size / image.height)
    width = max(1, round(image.width * scale))
    height = max(1, round(image.height * scale))
    resized = image.resize((width, height), Image.LANCZOS)
    canvas = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    canvas.paste(resized, ((size - width) // 2, (size - height) // 2), resized)
    return canvas


def logo_image(agent: str, size: int):
    """Square RGBA image of the official logo, or ``None`` when uninstalled."""
    if Image is None:
        return None
    path = logo_path(agent)
    if path is None:
        return None
    try:
        with Image.open(path) as source:
            image = source.convert('RGBA')
    except Exception:
        return None
    return _fit_square(image, size)
