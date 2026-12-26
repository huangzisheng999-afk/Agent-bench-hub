"""Bounded, loop-safe scanner for user-configured Additional Agent Search Folders."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Iterable

from .models import AgentDefinition, DEFAULT_EXCLUDED_DIRS, ScanDirConfig
from .validation import PEVersionInfo, is_unc_path, read_pe_version_info, verify_desktop_identity


_PRODUCT_SUBDIRS = frozenset({'resources', 'bin', 'versions', 'application', 'app.asar.unpacked'})
_DEFAULT_MAX_DIRS_BUDGET = 4000
_DEFAULT_TIME_BUDGET_SEC = 4.0


@dataclass
class PortableMatch:
    agent_id: str
    channel: str  # desktop | cli
    path: Path
    scan_root: str
    confidence: str = 'high'
    pe_info: PEVersionInfo = field(default_factory=PEVersionInfo)


@dataclass
class PortableScanSummary:
    matches: list[PortableMatch] = field(default_factory=list)
    dir_reports: list[dict[str, Any]] = field(default_factory=list)
    cancelled: bool = False


def scan_portable_directories(
    scan_dirs: Iterable[ScanDirConfig],
    catalog: Iterable[AgentDefinition],
    *,
    excluded_dir_names: Iterable[str] = DEFAULT_EXCLUDED_DIRS,
    cancel_event: threading.Event | None = None,
    pe_reader: Callable[[Path], PEVersionInfo] = read_pe_version_info,
    max_dirs_per_root: int = _DEFAULT_MAX_DIRS_BUDGET,
    time_budget_sec: float = _DEFAULT_TIME_BUDGET_SEC,
) -> PortableScanSummary:
    """Scan user-configured search folders in a single bounded pass.

    Protections:
      - Skips UNC/network paths by default.
      - Tracks canonical realpath to prevent Junction / symlink loops.
      - Enforces per-folder depth limit, directory budget, and time budget.
      - Supports cancellation without blocking UI.
      - Skips Cache / .git / node_modules noise while descending into legitimate product subdirs.
    """
    summary = PortableScanSummary()
    excluded_low = {d.lower() for d in excluded_dir_names if d} - _PRODUCT_SUBDIRS

    # Build fast lookup maps: lowercase filename -> list[AgentDefinition]
    desk_exe_map: dict[str, list[AgentDefinition]] = {}
    cli_exe_map: dict[str, list[AgentDefinition]] = {}
    for defn in catalog:
        seen_desk_exes: set[str] = set()
        for exe in (*defn.desktop_exe_names, *defn.compatible_desktop_exe_names):
            low = exe.lower()
            if low not in seen_desk_exes:
                seen_desk_exes.add(low)
                desk_exe_map.setdefault(low, []).append(defn)
        for exe in defn.cli_exe_names:
            cli_exe_map.setdefault(exe.lower(), []).append(defn)

    seen_roots: set[str] = set()

    for cfg in scan_dirs:
        if cancel_event and cancel_event.is_set():
            summary.cancelled = True
            break
        raw_path = str(cfg.path or '').strip()
        if not raw_path:
            continue
        if not cfg.enabled:
            summary.dir_reports.append({
                'path': raw_path, 'enabled': False, 'maxDepth': cfg.max_depth,
                'foundCount': None, 'lastScanned': None, 'status': 'disabled',
            })
            continue
        if is_unc_path(raw_path):
            summary.dir_reports.append({
                'path': raw_path, 'enabled': True, 'maxDepth': cfg.max_depth,
                'foundCount': 0, 'lastScanned': time.time(), 'status': 'network_skipped',
            })
            continue

        root = Path(os.path.expandvars(raw_path))
        norm_root = os.path.normcase(os.path.normpath(str(root)))
        if norm_root in seen_roots:
            continue
        seen_roots.add(norm_root)

        if not root.exists():
            drive = root.drive
            status = 'offline' if (drive and not Path(drive + '\\').exists()) else 'missing'
            summary.dir_reports.append({
                'path': raw_path, 'enabled': True, 'maxDepth': cfg.max_depth,
                'foundCount': 0, 'lastScanned': time.time(), 'status': status,
            })
            continue
        if not root.is_dir():
            summary.dir_reports.append({
                'path': raw_path, 'enabled': True, 'maxDepth': cfg.max_depth,
                'foundCount': 0, 'lastScanned': time.time(), 'status': 'error',
            })
            continue

        start_t = time.monotonic()
        visited_dirs: set[str] = set()
        dirs_scanned = 0
        found_in_root: set[tuple[str, str]] = set()
        max_depth = max(1, min(8, int(cfg.max_depth or 3)))

        def _walk(folder: Path, depth: int) -> None:
            nonlocal dirs_scanned
            if cancel_event and cancel_event.is_set():
                return
            if depth > max_depth or dirs_scanned >= max_dirs_per_root:
                return
            if time.monotonic() - start_t > time_budget_sec:
                return
            try:
                real_dir = os.path.normcase(os.path.realpath(str(folder)))
            except OSError:
                return
            if real_dir in visited_dirs:
                return
            visited_dirs.add(real_dir)
            dirs_scanned += 1

            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                return

            subdirs: list[Path] = []
            for entry in entries:
                if cancel_event and cancel_event.is_set():
                    return
                try:
                    name_low = entry.name.lower()
                    if entry.is_dir(follow_symlinks=True):
                        if name_low in excluded_low:
                            continue
                        if depth < max_depth:
                            subdirs.append(Path(entry.path))
                        continue
                    if not entry.is_file(follow_symlinks=True):
                        continue

                    fpath = Path(entry.path)
                    # Stage 2 & 3: Desktop EXE match + identity verification
                    if name_low in desk_exe_map:
                        for defn in desk_exe_map[name_low]:
                            all_expected = (*defn.desktop_exe_names, *defn.compatible_desktop_exe_names)
                            ok, conf, pe = verify_desktop_identity(
                                fpath,
                                expected_exes=all_expected,
                                product_keywords=defn.product_keywords,
                                publishers=defn.publishers,
                                exclude_keywords=defn.exclude_keywords,
                                pe_reader=pe_reader,
                            )
                            if ok:
                                summary.matches.append(PortableMatch(
                                    agent_id=defn.agent_id,
                                    channel='desktop',
                                    path=fpath,
                                    scan_root=raw_path,
                                    confidence=conf,
                                    pe_info=pe,
                                ))
                                found_in_root.add((defn.agent_id, 'desktop'))

                    # CLI EXE / script match
                    if name_low in cli_exe_map:
                        for defn in cli_exe_map[name_low]:
                            if name_low in {e.lower() for e in defn.desktop_exe_names}:
                                continue
                            summary.matches.append(PortableMatch(
                                agent_id=defn.agent_id,
                                channel='cli',
                                path=fpath,
                                scan_root=raw_path,
                                confidence='high',
                            ))
                            found_in_root.add((defn.agent_id, 'cli'))
                except OSError:
                    continue

            # Prioritize directories matching known agent dir keywords first
            for sub in subdirs:
                _walk(sub, depth + 1)

        _walk(root, 0)
        summary.dir_reports.append({
            'path': raw_path,
            'enabled': True,
            'maxDepth': max_depth,
            'foundCount': len({aid for aid, _ in found_in_root}),
            'lastScanned': time.time(),
            'status': 'cancelled' if (cancel_event and cancel_event.is_set()) else 'ok',
        })

    return summary
