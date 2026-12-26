"""Shared pytest fixtures for Tkinter UI tests under app/tests/.

Guarantees that:
1. tk._default_root is verified alive before any test uses it (never reusing a dead root).
2. Pending `after()` callbacks and child widgets are cleaned up on the main thread after each test.
3. `gc.collect()` runs on the main thread after widget teardown so tk.Variable / tk.Image
   objects are never finalized later from a background worker thread (which raises
   `RuntimeError: main thread is not in main loop`).
"""
from __future__ import annotations

import gc
import tkinter as tk

import pytest


def _is_root_alive(root: tk.Misc | None) -> bool:
    if root is None:
        return False
    try:
        return bool(root.winfo_exists())
    except tk.TclError:
        return False


def _cleanup_tk_root(root: tk.Misc | None) -> None:
    if not _is_root_alive(root):
        return
    try:
        after_ids = root.tk.call('after', 'info')
        if isinstance(after_ids, str):
            after_ids = root.tk.splitlist(after_ids)
        for aid in list(after_ids or ()):
            try:
                root.after_cancel(aid)
            except tk.TclError:
                pass
    except tk.TclError:
        pass
    try:
        for child in list(root.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass
    except tk.TclError:
        pass


@pytest.fixture(autouse=True)
def _stabilize_tk_lifecycle():
    root = getattr(tk, '_default_root', None)
    if root is not None and not _is_root_alive(root):
        tk._default_root = None
    yield
    root = getattr(tk, '_default_root', None)
    _cleanup_tk_root(root)
    gc.collect()
