"""Qoder-style composited page emergence transition for Tkinter desktop views.

Matches Qoder's settings/view route transition (`duration: 0.18s`,
`cubic-bezier(0.2, 0.8, 0.2, 1)`, `opacity: 0 -> 1`, `translateY: +8px -> 0`)
while holding the previous page bitmap seamlessly in place during off-screen
target rendering so tab switches never flash a blank background frame.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import time
import tkinter as tk

try:
    from PIL import Image, ImageTk
except Exception:  # pragma: no cover
    Image = None
    ImageTk = None

import ui_theme as T
from ui_bars import system_reduced_motion

QODER_REVEAL_MS = 180
QODER_REVEAL_OFFSET_PX = 8
QODER_EASE = (0.2, 0.8, 0.2, 1.0)
REVEAL_FRAME_MS = 10

QODER_THEME_FADE_MS = 160
QODER_THEME_EASE = (0.0, 0.0, 0.58, 1.0)
THEME_FRAME_MS = 16

_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_SWP_HIDEWINDOW = 0x0080
_PW_RENDERFULLCONTENT = 0x00000002
_DWMWA_TRANSITIONS_FORCEDISABLED = 3


if sys.platform == 'win32':
    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ('biSize', wintypes.DWORD),
            ('biWidth', wintypes.LONG),
            ('biHeight', wintypes.LONG),
            ('biPlanes', wintypes.WORD),
            ('biBitCount', wintypes.WORD),
            ('biCompression', wintypes.DWORD),
            ('biSizeImage', wintypes.DWORD),
            ('biXPelsPerMeter', wintypes.LONG),
            ('biYPelsPerMeter', wintypes.LONG),
            ('biClrUsed', wintypes.DWORD),
            ('biClrImportant', wintypes.DWORD),
        ]
else:  # pragma: no cover
    _BITMAPINFOHEADER = None


def cubic_bezier(p1x: float, p1y: float, p2x: float, p2y: float, t: float) -> float:
    """Evaluate a CSS ``cubic-bezier(p1x, p1y, p2x, p2y)`` curve at progress ``t``."""
    x = max(0.0, min(1.0, float(t)))
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0

    ax = 1.0 - 3.0 * p2x + 3.0 * p1x
    bx = 3.0 * p2x - 6.0 * p1x
    cx = 3.0 * p1x

    ay = 1.0 - 3.0 * p2y + 3.0 * p1y
    by = 3.0 * p2y - 6.0 * p1y
    cy = 3.0 * p1y

    u = x
    for _ in range(6):
        sample_x = ((ax * u + bx) * u + cx) * u - x
        if abs(sample_x) < 1e-5:
            break
        dx = (3.0 * ax * u + 2.0 * bx) * u + cx
        if abs(dx) < 1e-5:
            break
        u = max(0.0, min(1.0, u - sample_x / dx))
    else:
        lo, hi = 0.0, 1.0
        u = x
        for _ in range(12):
            sx = ((ax * u + bx) * u + cx) * u
            if abs(sx - x) < 1e-5:
                break
            if sx < x:
                lo = u
            else:
                hi = u
            u = 0.5 * (lo + hi)

    return max(0.0, min(1.0, ((ay * u + by) * u + cy) * u))


def qoder_reveal_ease(t: float) -> float:
    """Evaluate Qoder's ``cubic-bezier(0.2, 0.8, 0.2, 1)`` curve."""
    return cubic_bezier(*QODER_EASE, t)


def qoder_theme_ease(t: float) -> float:
    """Evaluate Qoder's theme crossfade ``ease-out`` curve."""
    return cubic_bezier(*QODER_THEME_EASE, t)


def reveal_frame_params(progress: float, offset_px: int = QODER_REVEAL_OFFSET_PX) -> tuple[float, int]:
    """Return ``(alpha, dy_px)`` for normalized time ``progress`` in ``[0, 1]``."""
    eased = qoder_reveal_ease(progress)
    alpha = max(0.0, min(1.0, eased))
    dy = max(0, int(round(offset_px * (1.0 - eased))))
    return alpha, dy


def _align_image_to_rect(src_img, bg_img, dx: int, dy: int):
    """Map ``src_img`` captured at ``(prev_x, prev_y)`` into ``bg_img`` at ``(sx, sy)``."""
    if src_img is None:
        return None
    pw, ph = bg_img.size
    if src_img.size == (pw, ph) and dx == 0 and dy == 0:
        return src_img
    aligned = bg_img.copy()
    aligned.paste(src_img, (int(dx), int(dy)))
    return aligned


def _capture_hwnd_rgb(hwnd: int, width: int, height: int):
    """Capture a Win32 HWND into a PIL RGB image via ``PrintWindow(PW_RENDERFULLCONTENT)``."""
    if sys.platform != 'win32' or Image is None or width < 2 or height < 2 or not hwnd:
        return None
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    wnd_dc = user32.GetDC(hwnd)
    if not wnd_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(wnd_dc)
    hbmp = None
    old = None
    try:
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = width
        bmi.biHeight = -height
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(wnd_dc, ctypes.byref(bmi), 0,
                                      ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            return None
        old = gdi32.SelectObject(mem_dc, hbmp)
        ok = user32.PrintWindow(hwnd, mem_dc, _PW_RENDERFULLCONTENT)
        if not ok:
            return None
        raw = ctypes.string_at(bits.value, width * height * 4)
        return Image.frombuffer('RGB', (width, height), raw, 'raw', 'BGRX', 0, 1).copy()
    except Exception:
        return None
    finally:
        if old:
            gdi32.SelectObject(mem_dc, old)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, wnd_dc)


def _toplevel_hwnd(widget: tk.Misc) -> int:
    """Return the outer Win32 top-level HWND for a Tk Toplevel (not its inner TkChild)."""
    hwnd = int(widget.winfo_id())
    if sys.platform == 'win32':
        try:
            parent = ctypes.windll.user32.GetParent(hwnd)
            if parent:
                return int(parent)
        except Exception:
            pass
    return hwnd


class PageRevealController:
    """Drives non-reflowing Qoder-style page emergence across tab switches."""

    def __init__(self, root: tk.Misc, *, duration_ms: int = QODER_REVEAL_MS,
                 offset_px: int = QODER_REVEAL_OFFSET_PX,
                 reduced_motion_fn=system_reduced_motion):
        self._root = root
        self._duration_s = max(0.05, float(duration_ms) / 1000.0)
        self._offset_px = max(1, int(offset_px))
        self._reduced_motion = reduced_motion_fn
        self._after_id = None
        self._gen = 0
        self._shield = None
        self._shield_canvas = None
        self._shield_photo = None
        self._shield_item = None
        self._overlay = None
        self._overlay_container = None
        self._target_img = None
        self._base_img = None
        self._bg_img = None
        self._photo = None
        self._img_item = None
        self._target_page = None
        self._expected_size = (0, 0)
        self._start_ts = 0.0
        self._first_step_pending = False
        self._shift_px = self._offset_px
        self._current_dy = 0

    @property
    def active(self) -> bool:
        return self._after_id is not None

    def _ensure_shield(self, bg_hex: str):
        if self._shield is not None:
            try:
                if self._shield.winfo_exists():
                    self._shield.configure(bg=bg_hex)
                    if self._shield_canvas is not None and self._shield_canvas.winfo_exists():
                        self._shield_canvas.configure(bg=bg_hex)
                    return self._shield
            except tk.TclError:
                self._shield = None
                self._shield_canvas = None
        shield = tk.Toplevel(self._root, bg=bg_hex, bd=0, highlightthickness=0)
        shield.overrideredirect(True)
        shield.withdraw()
        shield.update_idletasks()
        try:
            shield.attributes('-disabled', True)
        except tk.TclError:
            pass
        canvas = tk.Canvas(shield, bg=bg_hex, highlightthickness=0,
                           borderwidth=0, takefocus=0)
        canvas.pack(fill='both', expand=True)
        canvas.update_idletasks()
        if sys.platform == 'win32':
            try:
                user32 = ctypes.windll.user32
                inner_hwnd = int(shield.winfo_id())
                outer_hwnd = _toplevel_hwnd(shield)
                for hwnd in dict.fromkeys((outer_hwnd, inner_hwnd)):
                    ex = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
                    user32.SetWindowLongW(
                        hwnd, _GWL_EXSTYLE,
                        ex | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW | _WS_EX_TRANSPARENT,
                    )
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        wintypes.HWND(hwnd),
                        _DWMWA_TRANSITIONS_FORCEDISABLED,
                        ctypes.byref(ctypes.c_int(1)),
                        ctypes.sizeof(ctypes.c_int),
                    )
            except Exception:
                pass
        self._shield = shield
        self._shield_canvas = canvas
        return shield

    def _show_shield(self, bg_hex: str, x: int, y: int, width: int, height: int,
                     snapshot_img=None):
        shield = self._ensure_shield(bg_hex)
        w = max(2, int(width))
        h = max(2, int(height))
        canvas = self._shield_canvas
        if canvas is not None:
            canvas.delete('all')
            if snapshot_img is not None and ImageTk is not None:
                self._shield_photo = ImageTk.PhotoImage(snapshot_img, master=canvas)
                self._shield_item = canvas.create_image(0, 0, image=self._shield_photo, anchor='nw')
            else:
                self._shield_photo = None
                self._shield_item = None
        shield.geometry(f'{w}x{h}+{int(x)}+{int(y)}')
        try:
            if shield.state() == 'withdrawn':
                shield.deiconify()
        except tk.TclError:
            pass
        shield.update_idletasks()
        if sys.platform == 'win32':
            try:
                outer_hwnd = _toplevel_hwnd(shield)
                ctypes.windll.user32.SetWindowPos(
                    outer_hwnd, 0, int(x), int(y), w, h,
                    _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
                )
            except Exception:
                pass
        try:
            shield.lift(self._root)
        except tk.TclError:
            pass
        if sys.platform == 'win32':
            try:
                if canvas is not None and canvas.winfo_exists():
                    canvas.update_idletasks()
                    ctypes.windll.user32.UpdateWindow(int(canvas.winfo_id()))
                ctypes.windll.user32.UpdateWindow(int(shield.winfo_id()))
                outer_hwnd = _toplevel_hwnd(shield)
                if outer_hwnd != int(shield.winfo_id()):
                    ctypes.windll.user32.UpdateWindow(outer_hwnd)
            except Exception:
                pass
        else:
            shield.update()

    def _hide_shield(self):
        self._shield_photo = None
        self._shield_item = None
        if self._shield is None:
            return
        try:
            if self._shield.winfo_exists():
                if sys.platform == 'win32':
                    user32 = ctypes.windll.user32
                    inner_hwnd = int(self._shield.winfo_id())
                    outer_hwnd = _toplevel_hwnd(self._shield)
                    for hwnd in dict.fromkeys((inner_hwnd, outer_hwnd)):
                        user32.SetWindowPos(
                            hwnd, 0, 0, 0, 0, 0,
                            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_HIDEWINDOW,
                        )
                self._shield.withdraw()
        except Exception:
            pass

    def _ensure_overlay(self, container: tk.Misc, bg_hex: str) -> tk.Canvas:
        if (self._overlay is not None and self._overlay_container is container):
            try:
                if self._overlay.winfo_exists():
                    self._overlay.configure(bg=bg_hex)
                    return self._overlay
            except tk.TclError:
                self._overlay = None
        elif self._overlay is not None:
            try:
                self._overlay.destroy()
            except tk.TclError:
                pass
            self._overlay = None
        overlay = tk.Canvas(container, bg=bg_hex, highlightthickness=0,
                            borderwidth=0, takefocus=0)
        self._overlay = overlay
        self._overlay_container = container
        return overlay

    def _cancel_overlay(self):
        """Abort any in-progress overlay animation without touching the Win32 shield."""
        self._gen += 1
        if self._after_id is not None:
            try:
                self._root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._overlay is not None:
            try:
                if self._overlay.winfo_exists():
                    self._overlay.place_forget()
            except tk.TclError:
                pass
        self._target_img = None
        self._base_img = None
        self._bg_img = None
        self._photo = None
        self._img_item = None
        self._target_page = None
        self._expected_size = (0, 0)
        self._current_dy = 0

    def cancel(self):
        """Abort any in-progress reveal and immediately show the live page."""
        self._cancel_overlay()
        self._hide_shield()

    def destroy(self):
        """Tear down overlay and pooled Win32 shield."""
        self.cancel()
        if self._overlay is not None:
            try:
                if self._overlay.winfo_exists():
                    self._overlay.destroy()
            except tk.TclError:
                pass
            self._overlay = None
            self._overlay_container = None
        if self._shield is not None:
            try:
                if self._shield.winfo_exists():
                    self._shield.destroy()
            except tk.TclError:
                pass
            self._shield = None
            self._shield_canvas = None

    def start_from_image(self, container: tk.Misc, target_page: tk.Misc,
                         target_img, bg_hex: str, *,
                         rx: int, ry: int, shift_px: int,
                         prev_img=None, keep_shield: bool = False):
        """Play reveal from an already-captured PIL RGB image (also used in tests)."""
        if keep_shield:
            self._cancel_overlay()
        else:
            self.cancel()
        self._gen += 1
        gen = self._gen
        pw, ph = target_img.size
        overlay = self._ensure_overlay(container, bg_hex)
        overlay.delete('all')
        bg_img = Image.new('RGB', (pw, ph), bg_hex)
        # Always emerge from the clean theme canvas (bg_img) rather than
        # blending the previous page bitmap, so prior-page ghosts never linger
        # or flash back over the new page during the upward fade reveal.
        base_img = bg_img
        self._target_img = target_img
        self._base_img = base_img
        self._bg_img = bg_img
        self._target_page = target_page
        self._expected_size = (pw, ph)
        self._shift_px = max(1, int(shift_px))

        first_progress = min(0.18, REVEAL_FRAME_MS / (self._duration_s * 1000.0))
        alpha0, dy0 = reveal_frame_params(first_progress, self._shift_px)
        self._current_dy = dy0
        frame0 = Image.blend(base_img, target_img, alpha0)
        self._photo = ImageTk.PhotoImage(frame0, master=overlay)
        self._img_item = overlay.create_image(0, dy0, image=self._photo, anchor='nw')
        overlay.place(in_=container, x=rx, y=ry, width=pw, height=ph)
        tk.Misc.lift(overlay)
        overlay.update_idletasks()
        if sys.platform == 'win32':
            try:
                ctypes.windll.user32.UpdateWindow(int(overlay.winfo_id()))
            except Exception:
                pass

        self._first_step_pending = True
        self._start_ts = time.monotonic()
        self._after_id = self._root.after(REVEAL_FRAME_MS, lambda g=gen: self._step(g))

    def _step(self, gen: int):
        self._after_id = None
        if gen != self._gen or self._overlay is None:
            return
        try:
            if (not self._root.winfo_exists()
                    or not self._overlay.winfo_exists()
                    or (self._target_page is not None
                        and (not self._target_page.winfo_exists()
                             or (self._target_page.winfo_width(),
                                 self._target_page.winfo_height()) != self._expected_size))):
                self.cancel()
                return
        except tk.TclError:
            self.cancel()
            return

        now = time.monotonic()
        if self._first_step_pending:
            self._first_step_pending = False
            if (now - self._start_ts) > 0.036:
                self._start_ts = now - 0.032
        elapsed = max(0.0, now - self._start_ts)
        progress = elapsed / self._duration_s
        if progress >= 1.0:
            self.cancel()
            return

        alpha, dy = reveal_frame_params(progress, self._shift_px)
        self._current_dy = dy
        try:
            frame = Image.blend(self._base_img, self._target_img, alpha)
            self._photo.paste(frame)
            self._overlay.coords(self._img_item, 0, dy)
        except Exception:
            self.cancel()
            return
        self._after_id = self._root.after(REVEAL_FRAME_MS, lambda g=gen: self._step(g))

    def transition(self, container: tk.Misc, tabs: tk.Misc, target_page: tk.Misc,
                   switch_fn, *, scale: float = 1.0, animate: bool = True,
                   freeze_fn=None) -> bool:
        """Switch pages and run Qoder's 180ms upward fade reveal without blank flashes.

        Returns ``True`` if an animated reveal started, ``False`` for immediate swap.
        """
        self.cancel()
        can_animate = (
            animate
            and sys.platform == 'win32'
            and Image is not None
            and ImageTk is not None
            and not self._reduced_motion()
            and bool(self._root.winfo_viewable())
            and bool(container.winfo_viewable())
        )
        if not can_animate:
            if callable(freeze_fn):
                freeze_fn(container, switch_fn)
            else:
                switch_fn()
            return False

        bg_hex = T.BG
        user32 = ctypes.windll.user32
        mh = int(container.winfo_id())

        # Capture the live previous page before hiding it so the shield never
        # displays a blank solid rectangle while the target tab renders.
        prev_page = None
        prev_img = None
        prev_x = tabs.winfo_rootx()
        prev_y = tabs.winfo_rooty()
        prev_w = max(2, tabs.winfo_width())
        prev_h = max(2, tabs.winfo_height())
        try:
            sel = tabs.select()
            if sel:
                prev_page = tabs.nametowidget(sel)
        except Exception:
            prev_page = None
        if prev_page is not None and prev_page is not target_page:
            try:
                if prev_page.winfo_exists() and prev_page.winfo_width() >= 24:
                    prev_x = prev_page.winfo_rootx()
                    prev_y = prev_page.winfo_rooty()
                    prev_w = prev_page.winfo_width()
                    prev_h = prev_page.winfo_height()
                    prev_img = _capture_hwnd_rgb(int(prev_page.winfo_id()), prev_w, prev_h)
            except Exception:
                prev_img = None

        if prev_w < 24 or prev_h < 24:
            if callable(freeze_fn):
                freeze_fn(container, switch_fn)
            else:
                switch_fn()
            return False

        entry_gen = self._gen
        try:
            self._show_shield(bg_hex, prev_x, prev_y, prev_w, prev_h, prev_img)
            user32.SendMessageW(mh, 0x000B, 0, 0)
            try:
                switch_fn()
                if container.winfo_exists():
                    container.update_idletasks()
                pw = max(2, target_page.winfo_width())
                ph = max(2, target_page.winfo_height())
                sx = target_page.winfo_rootx()
                sy = target_page.winfo_rooty()
                bg_for_align = Image.new('RGB', (pw, ph), bg_hex)
                aligned_prev = _align_image_to_rect(prev_img, bg_for_align, prev_x - sx, prev_y - sy)
                if (sx, sy, pw, ph) != (prev_x, prev_y, prev_w, prev_h):
                    self._show_shield(bg_hex, sx, sy, pw, ph, aligned_prev)
            finally:
                if container.winfo_exists():
                    user32.SendMessageW(mh, 0x000B, 1, 0)
                    user32.RedrawWindow(
                        mh, None, None, 0x0001 | 0x0004 | 0x0080 | 0x0100,
                    )
            self._root.update()
            if self._gen != entry_gen or not target_page.winfo_exists() or not container.winfo_exists():
                if self._gen == entry_gen:
                    self.cancel()
                return False
            pw = target_page.winfo_width()
            ph = target_page.winfo_height()
            if pw < 24 or ph < 24:
                self.cancel()
                return False
            target_img = _capture_hwnd_rgb(int(target_page.winfo_id()), pw, ph)
            if target_img is None:
                self.cancel()
                return False
            rx = target_page.winfo_rootx() - container.winfo_rootx()
            ry = target_page.winfo_rooty() - container.winfo_rooty()
            shift_px = max(4, int(round(self._offset_px * max(1.0, float(scale)))))
            self.start_from_image(container, target_page, target_img, bg_hex,
                                  rx=rx, ry=ry, shift_px=shift_px,
                                  keep_shield=True)
            self._hide_shield()
            return True
        except Exception:
            self.cancel()
            return False

    def reveal_subview(self, container: tk.Misc, target_widget: tk.Misc,
                       switch_fn, *, scale: float = 1.0, animate: bool = True,
                       freeze_fn=None) -> bool:
        """Run Qoder's 180ms upward fade reveal for an in-page sub-view switch."""
        self.cancel()
        can_animate = (
            animate
            and sys.platform == 'win32'
            and Image is not None
            and ImageTk is not None
            and not self._reduced_motion()
            and bool(self._root.winfo_viewable())
            and bool(container.winfo_viewable())
            and bool(target_widget.winfo_viewable())
        )
        if not can_animate:
            if callable(freeze_fn):
                freeze_fn(container, switch_fn)
            else:
                switch_fn()
            return False

        bg_hex = T.BG
        user32 = ctypes.windll.user32
        mh = int(container.winfo_id())
        pw = target_widget.winfo_width()
        ph = target_widget.winfo_height()
        if pw < 24 or ph < 24:
            if callable(freeze_fn):
                freeze_fn(container, switch_fn)
            else:
                switch_fn()
            return False
        px = target_widget.winfo_rootx()
        py = target_widget.winfo_rooty()
        prev_img = _capture_hwnd_rgb(int(target_widget.winfo_id()), pw, ph)
        entry_gen = self._gen
        try:
            self._show_shield(bg_hex, px, py, pw, ph, prev_img)
            user32.SendMessageW(mh, 0x000B, 0, 0)
            try:
                switch_fn()
                if container.winfo_exists():
                    container.update_idletasks()
            finally:
                if container.winfo_exists():
                    user32.SendMessageW(mh, 0x000B, 1, 0)
                    user32.RedrawWindow(
                        mh, None, None, 0x0001 | 0x0004 | 0x0080 | 0x0100,
                    )
            self._root.update()
            if self._gen != entry_gen or not target_widget.winfo_exists() or not container.winfo_exists():
                if self._gen == entry_gen:
                    self.cancel()
                return False
            tw = target_widget.winfo_width()
            th = target_widget.winfo_height()
            if tw < 24 or th < 24:
                self.cancel()
                return False
            target_img = _capture_hwnd_rgb(int(target_widget.winfo_id()), tw, th)
            if target_img is None:
                self.cancel()
                return False
            rx = target_widget.winfo_rootx() - container.winfo_rootx()
            ry = target_widget.winfo_rooty() - container.winfo_rooty()
            shift_px = max(4, int(round(self._offset_px * max(1.0, float(scale)))))
            self.start_from_image(container, target_widget, target_img, bg_hex,
                                  rx=rx, ry=ry, shift_px=shift_px,
                                  keep_shield=True)
            self._hide_shield()
            return True
        except Exception:
            self.cancel()
            return False


class ThemeCrossfadeController:
    """Qoder-style 160ms ease-out cross-dissolve for live season/weather theme remounts.

    Matches Qoder's ``html[data-qoder-theme-transition="fade"]``
    (``160ms ease-out`` ``startViewTransition``) while holding the pre-remount
    client snapshot in a Win32 shield so destroying & rebuilding Tk widgets
    never exposes an intermediate blank frame.
    """

    def __init__(self, root: tk.Misc, *, duration_ms: int = QODER_THEME_FADE_MS,
                 reduced_motion_fn=system_reduced_motion):
        self._root = root
        self._duration_s = max(0.04, float(duration_ms) / 1000.0)
        self._reduced_motion = reduced_motion_fn
        self._shield_helper = PageRevealController(root, reduced_motion_fn=reduced_motion_fn)
        self._after_id = None
        self._gen = 0
        self._overlay = None
        self._photo = None
        self._img_item = None
        self._old_img = None
        self._new_img = None
        self._expected_size = (0, 0)
        self._start_ts = 0.0
        self._first_step_pending = False

    @property
    def active(self) -> bool:
        return self._after_id is not None

    def can_animate(self) -> bool:
        try:
            return (
                sys.platform == 'win32'
                and Image is not None
                and ImageTk is not None
                and not self._reduced_motion()
                and bool(self._root.winfo_exists())
                and bool(self._root.winfo_viewable())
            )
        except tk.TclError:
            return False

    def capture_and_hold(self, bg_hex: str):
        """Capture the current client window and freeze it on screen behind a Win32 shield."""
        self.cancel()
        if not self.can_animate():
            return None
        try:
            rw = int(self._root.winfo_width())
            rh = int(self._root.winfo_height())
            if rw < 48 or rh < 48:
                return None
            rx = int(self._root.winfo_rootx())
            ry = int(self._root.winfo_rooty())
            old_img = _capture_hwnd_rgb(int(self._root.winfo_id()), rw, rh)
            if old_img is None:
                return None
            self._shield_helper._show_shield(bg_hex, rx, ry, rw, rh, old_img)
            return old_img
        except Exception:
            self._shield_helper._hide_shield()
            return None

    def release_hold(self):
        self._shield_helper._hide_shield()

    def start_from_images(self, old_img, new_img, bg_hex: str, *, keep_shield: bool = False):
        """Play the 160ms ease-out cross-dissolve between two captured PIL RGB images."""
        if not keep_shield:
            self.cancel()
        else:
            self._cancel_overlay()
        self._gen += 1
        gen = self._gen
        pw, ph = new_img.size
        if old_img.size != (pw, ph):
            old_img = old_img.resize((pw, ph), Image.Resampling.BILINEAR)
        overlay = tk.Canvas(self._root, bg=bg_hex, highlightthickness=0,
                            borderwidth=0, takefocus=0)
        self._overlay = overlay
        self._old_img = old_img
        self._new_img = new_img
        self._expected_size = (pw, ph)

        first_progress = min(0.22, THEME_FRAME_MS / (self._duration_s * 1000.0))
        alpha0 = qoder_theme_ease(first_progress)
        frame0 = Image.blend(old_img, new_img, alpha0)
        self._photo = ImageTk.PhotoImage(frame0, master=overlay)
        self._img_item = overlay.create_image(0, 0, image=self._photo, anchor='nw')
        overlay.place(x=0, y=0, width=pw, height=ph)
        tk.Misc.lift(overlay)
        overlay.update_idletasks()
        if sys.platform == 'win32':
            try:
                ctypes.windll.user32.UpdateWindow(int(overlay.winfo_id()))
            except Exception:
                pass
        if keep_shield:
            self._shield_helper._hide_shield()

        self._first_step_pending = True
        self._start_ts = time.monotonic()
        self._after_id = self._root.after(THEME_FRAME_MS, lambda g=gen: self._step(g))

    def finish(self, old_img, bg_hex: str) -> bool:
        """Capture newly mounted theme and cross-dissolve from ``old_img`` over 160ms."""
        if old_img is None or not self.can_animate():
            self.release_hold()
            return False
        try:
            self._root.update()
            rw = int(self._root.winfo_width())
            rh = int(self._root.winfo_height())
            if rw < 48 or rh < 48:
                self.release_hold()
                return False
            new_img = _capture_hwnd_rgb(int(self._root.winfo_id()), rw, rh)
            if new_img is None:
                self.release_hold()
                return False
            self.start_from_images(old_img, new_img, bg_hex, keep_shield=True)
            return True
        except Exception:
            self.cancel()
            return False

    def _step(self, gen: int):
        self._after_id = None
        if gen != self._gen or self._overlay is None:
            return
        try:
            if (not self._root.winfo_exists()
                    or not self._overlay.winfo_exists()
                    or (self._root.winfo_width(), self._root.winfo_height()) != self._expected_size):
                self.cancel()
                return
        except tk.TclError:
            self.cancel()
            return

        now = time.monotonic()
        if self._first_step_pending:
            self._first_step_pending = False
            if (now - self._start_ts) > 0.04:
                self._start_ts = now - 0.032
        progress = max(0.0, now - self._start_ts) / self._duration_s
        if progress >= 1.0:
            self.cancel()
            return

        alpha = qoder_theme_ease(progress)
        try:
            frame = Image.blend(self._old_img, self._new_img, alpha)
            self._photo.paste(frame)
        except Exception:
            self.cancel()
            return
        self._after_id = self._root.after(THEME_FRAME_MS, lambda g=gen: self._step(g))

    def _cancel_overlay(self):
        self._gen += 1
        if self._after_id is not None:
            try:
                self._root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._overlay is not None:
            try:
                if self._overlay.winfo_exists():
                    self._overlay.destroy()
            except tk.TclError:
                pass
            self._overlay = None
        self._photo = None
        self._img_item = None
        self._old_img = None
        self._new_img = None
        self._expected_size = (0, 0)

    def cancel(self):
        self._cancel_overlay()
        self._shield_helper._hide_shield()

    def destroy(self):
        self.cancel()
        self._shield_helper.destroy()
