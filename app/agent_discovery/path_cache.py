"""Persistent local discovery cache with atomic writes, mandatory re-verification, and corruption recovery."""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any

from .models import atomic_write_json, config_file_lock, load_shared_state, update_shared_state
from .validation import is_non_empty_file


CACHE_SCHEMA_VERSION = 1


def cache_file_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / '.agent-bench' / 'discovery_cache.json'


def staged_cache_file_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / '.agent-bench' / 'discovery_cache.staged.json'


def cache_rev_file_path(home: Path | None = None, result_revision: int = 0) -> Path:
    base = home or Path.home()
    return base / '.agent-bench' / f'discovery_cache.rev{int(result_revision)}.json'


def _parse_cache_rev_name(name: str) -> int | None:
    prefix = 'discovery_cache.rev'
    suffix = '.json'
    if not (name.startswith(prefix) and name.endswith(suffix)):
        return None
    mid = name[len(prefix):-len(suffix)]
    if not mid.isdigit():
        return None
    return int(mid)


def _read_cache_payload(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text('utf-8-sig'))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get('version') != CACHE_SCHEMA_VERSION:
        return None
    return raw


def _extract_valid_cache_entries(raw: dict[str, Any], shared: dict[str, Any], *, require_exact_rev: bool = False) -> dict[str, dict[str, Any]] | None:
    try:
        file_epoch = int(raw.get('cacheEpoch', 0) or 0)
    except (TypeError, ValueError):
        file_epoch = 0
    if shared['cacheEpoch'] > 0 and file_epoch < shared['cacheEpoch']:
        return None
    committed_rev = int(shared.get('resultRevision', 0) or 0)
    if 'resultRevision' in raw:
        try:
            file_rev = int(raw.get('resultRevision', 0) or 0)
        except (TypeError, ValueError):
            return None
        if require_exact_rev:
            if committed_rev <= 0 or file_rev != committed_rev:
                return None
        elif file_rev > committed_rev:
            return None
    elif require_exact_rev:
        return None
    entries = raw.get('agents')
    if not isinstance(entries, dict):
        return None
    return {str(k): v for k, v in entries.items() if isinstance(v, dict)}


def load_discovery_cache(home: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load cached installation entries strictly verified against committed cacheEpoch and resultRevision."""
    shared = load_shared_state(home)
    committed_rev = int(shared.get('resultRevision', 0) or 0)
    if committed_rev > 0:
        # 1) Generation-isolated rev<committed> file takes priority (immune to later failed stage/discard)
        rev_raw = _read_cache_payload(cache_rev_file_path(home, committed_rev))
        if rev_raw is not None:
            recovered = _extract_valid_cache_entries(rev_raw, shared, require_exact_rev=True)
            if recovered is not None:
                return recovered
        # 2) Backward compatibility with legacy staged file if exact rev matches
        staged_raw = _read_cache_payload(staged_cache_file_path(home))
        if staged_raw is not None:
            recovered = _extract_valid_cache_entries(staged_raw, shared, require_exact_rev=True)
            if recovered is not None:
                return recovered
        # 3) Formal file MUST match committed_rev exactly — never fall back to an older generation!
        raw = _read_cache_payload(cache_file_path(home))
        if raw is None:
            return {}
        valid = _extract_valid_cache_entries(raw, shared, require_exact_rev=True)
        return valid if valid is not None else {}

    raw = _read_cache_payload(cache_file_path(home))
    if raw is None:
        return {}
    valid = _extract_valid_cache_entries(raw, shared, require_exact_rev=False)
    return valid if valid is not None else {}


def save_discovery_cache(
    entries: dict[str, dict[str, Any]],
    home: Path | None = None,
    *,
    config_revision: int | None = None,
    cache_epoch: int | None = None,
    result_revision: int | None = None,
    staged: bool = False,
    raise_on_error: bool = False,
) -> None:
    shared = load_shared_state(home)
    payload: dict[str, Any] = {
        'version': CACHE_SCHEMA_VERSION,
        'updatedAt': time.time(),
        'configRevision': int(config_revision) if config_revision is not None else shared['configRevision'],
        'cacheEpoch': int(cache_epoch) if cache_epoch is not None else shared['cacheEpoch'],
        'agents': entries,
    }
    if result_revision is not None:
        payload['resultRevision'] = int(result_revision)
    if staged:
        target = cache_rev_file_path(home, result_revision) if result_revision is not None else staged_cache_file_path(home)
    else:
        target = cache_file_path(home)
    try:
        atomic_write_json(target, payload)
    except OSError:
        if raise_on_error:
            raise


def gc_old_discovery_caches(home: Path | None = None, committed_rev: int = 0) -> None:
    """Remove cache rev files strictly older than committed_rev (never deleting committed_rev)."""
    base_dir = (home or Path.home()) / '.agent-bench'
    if not base_dir.is_dir():
        return
    try:
        staged_cache_file_path(home).unlink(missing_ok=True)
    except OSError:
        pass
    try:
        for child in base_dir.iterdir():
            rev = _parse_cache_rev_name(child.name)
            if rev is not None and rev < int(committed_rev):
                try:
                    child.unlink(missing_ok=True)
                except OSError:
                    pass
    except OSError:
        pass


def promote_staged_discovery_cache(home: Path | None = None, result_revision: int | None = None) -> None:
    if result_revision is not None:
        staged = cache_rev_file_path(home, result_revision)
        gc_old_discovery_caches(home, committed_rev=int(result_revision))
    else:
        staged = staged_cache_file_path(home)
    if not staged.is_file():
        return
    target = cache_file_path(home)
    for attempt in range(10):
        try:
            staged.replace(target)
            return
        except OSError:
            time.sleep(0.01 * (attempt + 1))


def discard_staged_discovery_cache(home: Path | None = None, result_revision: int | None = None) -> None:
    try:
        if result_revision is not None:
            shared = load_shared_state(home)
            committed_rev = int(shared.get('resultRevision', 0) or 0)
            if int(result_revision) != committed_rev:
                cache_rev_file_path(home, result_revision).unlink(missing_ok=True)
        else:
            staged_cache_file_path(home).unlink(missing_ok=True)
    except OSError:
        pass


def clear_discovery_cache(home: Path | None = None) -> bool:
    """Clear only the discovery cache and bump cross-process cacheEpoch; never touches manual overrides or custom scan folders."""
    path = cache_file_path(home)
    base_dir = path.parent
    cleared = False
    with config_file_lock(home):
        try:
            if path.is_file():
                path.unlink()
                cleared = True
        except OSError:
            pass
        try:
            if staged_cache_file_path(home).is_file():
                staged_cache_file_path(home).unlink()
                cleared = True
        except OSError:
            pass
        if base_dir.is_dir():
            try:
                for child in base_dir.iterdir():
                    if _parse_cache_rev_name(child.name) is not None:
                        try:
                            child.unlink()
                            cleared = True
                        except OSError:
                            pass
            except OSError:
                pass
        update_shared_state(home, bump_cache_epoch=True)
    return cleared


def file_fingerprint(path: Path | str) -> tuple[int, int] | None:
    try:
        st = Path(path).stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def verify_cached_path(entry: dict[str, Any], channel: str) -> tuple[Path | None, bool]:
    """Re-verify a cached path on disk.

    Returns (path_or_none, fingerprint_unchanged).
    Never returns a missing or 0-byte file as valid!
    """
    raw = str(entry.get(f'{channel}_exe') or '').strip()
    if not raw:
        return None, False
    p = Path(raw)
    if not is_non_empty_file(p):
        return None, False
    fp = file_fingerprint(p)
    old_mtime = entry.get(f'{channel}_mtime_ns')
    old_size = entry.get(f'{channel}_size')
    unchanged = (fp is not None and fp[0] == old_mtime and fp[1] == old_size)
    return p, unchanged
