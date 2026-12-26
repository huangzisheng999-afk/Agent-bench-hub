"""Unified multi-source Agent Discovery resolver, scorer, deduplicator, and service."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import threading
import time
from typing import Any, Callable

from .catalog import build_agent_catalog, expand_template_path
from .diagnostics import build_diagnostics_report
from .models import (
    AgentDefinition,
    AgentInstallation,
    ConfigReadError,
    DiscoveryCandidate,
    DiscoveryConfig,
    DiscoveryIssue,
    DiscoveryResult,
    DiscoverySource,
    ManualPathValidationError,
    ResolvedExecutable,
    ScanDirConfig,
    ValidationStatus,
    config_file_lock,
    discard_staged_scan_dir_stats,
    load_discovery_config,
    load_scan_dir_stats,
    load_shared_state,
    promote_staged_scan_dir_stats,
    save_discovery_config,
    save_scan_dir_stats,
    scan_stats_rev_path,
    update_shared_state,
)
from .path_cache import (
    clear_discovery_cache,
    discard_staged_discovery_cache,
    file_fingerprint,
    load_discovery_cache,
    promote_staged_discovery_cache,
    save_discovery_cache,
    verify_cached_path,
)
from .portable_scan import PortableMatch, scan_portable_directories
from .process_discovery import RunningProcessInfo, running_exe_map, snapshot_running_processes
from .shortcuts import (
    ShortcutRecord,
    desktop_shortcut_dirs,
    scan_shortcuts_in_dirs,
    start_menu_shortcut_dirs,
)
from .validation import (
    PEVersionInfo,
    canonical_path_key,
    check_cli_candidate,
    compute_manual_identity_fingerprint,
    expand_local_path,
    has_desktop_bundle_structure,
    has_valid_pe_structure,
    is_likely_cli_only_path,
    is_non_empty_file,
    manual_confirmation_matches,
    path_looks_suspicious,
    read_pe_version_info,
    validate_manual_path,
    verify_desktop_identity,
)
from .windows_packages import MsixPackageInfo, find_app_execution_alias, query_msix_package
from .windows_registry import RegistryIndex, build_registry_index, clean_registry_path


DESKTOP_SCORES: dict[str, int] = {
    DiscoverySource.MANUAL.value: 1000,
    DiscoverySource.MSIX.value: 900,
    DiscoverySource.REGISTRY_UNINSTALL.value: 850,
    DiscoverySource.REGISTRY_APP_PATHS.value: 820,
    DiscoverySource.RUNNING_PROCESS.value: 800,
    DiscoverySource.DEFAULT_PATH.value: 750,
    DiscoverySource.SHORTCUT_DESKTOP.value: 700,
    DiscoverySource.SHORTCUT_START_MENU.value: 680,
    DiscoverySource.CUSTOM_SCAN_DIR.value: 650,
    DiscoverySource.HISTORY_CACHE.value: 500,
}

CLI_SCORES: dict[str, int] = {
    DiscoverySource.MANUAL.value: 1000,
    DiscoverySource.BUNDLED_CLI.value: 880,
    DiscoverySource.PROCESS_PATH.value: 820,
    DiscoverySource.REGISTRY_USER_PATH.value: 780,
    DiscoverySource.REGISTRY_SYSTEM_PATH.value: 760,
    DiscoverySource.PACKAGE_MANAGER.value: 740,
    DiscoverySource.APP_EXECUTION_ALIAS.value: 720,
    DiscoverySource.DEFAULT_PATH.value: 700,
    DiscoverySource.RUNNING_PROCESS.value: 680,
    DiscoverySource.CUSTOM_SCAN_DIR.value: 650,
    DiscoverySource.HISTORY_CACHE.value: 500,
}


def package_manager_dirs(
    home: Path,
    local_app: Path,
    roaming: Path,
    program_data: Path | None = None,
) -> list[str]:
    pdata = program_data or Path(os.environ.get('ProgramData') or r'C:\ProgramData')
    candidates = [
        roaming / 'npm',
        local_app / 'pnpm',
        roaming / 'pnpm',
        local_app / 'Yarn' / 'bin',
        home / '.bun' / 'bin',
        home / '.local' / 'bin',
        home / '.cargo' / 'bin',
        home / 'go' / 'bin',
        home / 'scoop' / 'shims',
        pdata / 'chocolatey' / 'bin',
        local_app / 'Microsoft' / 'WinGet' / 'Links',
        local_app / 'Programs' / 'nodejs',
        home / '.uv' / 'bin',
        home / 'miniconda3' / 'Scripts',
        home / 'anaconda3' / 'Scripts',
    ]
    out: list[str] = []
    seen: set[str] = set()
    for d in candidates:
        try:
            if d.is_dir():
                norm = os.path.normcase(os.path.normpath(str(d)))
                if norm not in seen:
                    seen.add(norm)
                    out.append(str(d))
        except OSError:
            continue
    return out


class _DirExeIndex:
    """Per-scan read-only directory file index eliminating redundant nt._path_exists syscalls."""

    def __init__(self) -> None:
        self._dirs: dict[str, dict[str, str]] = {}
        raw_pathext = os.environ.get('PATHEXT', '.COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC')
        self._pathext: tuple[str, ...] = tuple(
            ext.lower() for ext in raw_pathext.split(os.pathsep) if ext.strip()
        )

    def _entries(self, directory: str) -> dict[str, str]:
        norm = os.path.normcase(os.path.normpath(directory))
        cached = self._dirs.get(norm)
        if cached is not None:
            return cached
        mapping: dict[str, str] = {}
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    try:
                        if entry.is_file():
                            mapping.setdefault(entry.name.lower(), entry.path)
                    except OSError:
                        continue
        except OSError:
            pass
        self._dirs[norm] = mapping
        return mapping

    def which(self, cmd: str, dirs: list[str]) -> Path | None:
        if not cmd or not dirs:
            return None
        cmd_low = cmd.lower()
        has_ext = os.path.splitext(cmd_low)[1] in self._pathext
        candidates = (cmd_low,) if has_ext else tuple(cmd_low + ext for ext in self._pathext)
        for d in dirs:
            if not d:
                continue
            entries = self._entries(d)
            if not entries:
                continue
            for cand_name in candidates:
                hit = entries.get(cand_name)
                if hit:
                    p = Path(hit)
                    if p.is_file():
                        return p
        return None


def _which_in_dirs(cmd: str, dirs: list[str], dir_index: _DirExeIndex | None = None) -> Path | None:
    if not cmd or not dirs:
        return None
    if dir_index is not None and os.name == 'nt' and os.path.sep not in cmd and '/' not in cmd:
        return dir_index.which(cmd, dirs)
    joined = os.pathsep.join(dirs)
    hit = shutil.which(cmd, path=joined)
    if hit:
        p = Path(hit)
        if p.is_file():
            return p
    return None


def _all_desktop_exes(defn: AgentDefinition) -> tuple[str, ...]:
    return (*defn.desktop_exe_names, *defn.compatible_desktop_exe_names)


def _has_overlapping_desktop_cli_exe(defn: AgentDefinition) -> bool:
    desk_low = {e.lower() for e in _all_desktop_exes(defn)}
    cli_low = {e.lower() for e in defn.cli_exe_names}
    return bool(desk_low & cli_low)


def _evaluate_desktop_identity_score(
    defn: AgentDefinition,
    path: Path,
    pe: PEVersionInfo,
) -> tuple[int, list[str]]:
    """Compute Layer-2 product identity strength and explainable evidence tags."""
    id_score = 0
    evidence: list[str] = []
    pname_low = (pe.product_name or '').strip().lower()
    cname_low = (pe.company_name or '').strip().lower()
    orig_low = (pe.original_filename or '').strip().lower()
    meta_blob = f'{pname_low} {cname_low} {(pe.file_description or "").lower()} {orig_low}'.strip()

    exact_targets = {defn.display_name.lower(), *(k.lower() for k in defn.product_keywords[:2])}
    if pname_low and pname_low in exact_targets:
        id_score += 45
        evidence.append(f'exact_product_name:{pe.product_name}')
    elif meta_blob and any(k.lower() in meta_blob for k in defn.product_keywords):
        id_score += 25
        evidence.append('product_keyword_match')

    exe_low = path.name.lower()
    pref_exes = [e.lower() for e in defn.desktop_exe_names]
    if pref_exes and exe_low == pref_exes[0]:
        id_score += 20
        evidence.append('preferred_exe_name')
    elif exe_low in pref_exes:
        id_score += 12
        evidence.append('desktop_exe_name')
    elif exe_low in {e.lower() for e in defn.compatible_desktop_exe_names}:
        evidence.append('compatible_exe_name')

    if orig_low and orig_low in pref_exes:
        id_score += 15
        evidence.append(f'original_filename:{pe.original_filename}')

    if cname_low and any(pub.lower() in cname_low for pub in defn.publishers):
        id_score += 10
        evidence.append(f'publisher:{pe.company_name}')

    parent_low = str(path.parent).lower()
    if any(kw.lower() in parent_low for kw in defn.dir_keywords):
        id_score += 10
        evidence.append('install_dir_keyword')
    if has_desktop_bundle_structure(path):
        id_score += 8
        evidence.append('desktop_bundle_structure')
    if path_looks_suspicious(path):
        id_score -= 35
        evidence.append('suspicious_path_penalty')
    return id_score, evidence


def _dedup_candidates(candidates: list[DiscoveryCandidate]) -> list[DiscoveryCandidate]:
    """Deduplicate candidates referring to the same canonical file, merging source evidence deterministically."""
    by_key: dict[str, DiscoveryCandidate] = {}
    order: list[str] = []
    for c in candidates:
        key = c.canonical_key or canonical_path_key(c.path) or f'{c.source}:{c.package_identity}'
        c.canonical_key = key
        if key not in by_key:
            c.merged_sources = [c.source]
            by_key[key] = c
            order.append(key)
        else:
            existing = by_key[key]
            if c.source not in existing.merged_sources:
                existing.merged_sources.append(c.source)
            for ev in c.identity_evidence:
                if ev not in existing.identity_evidence:
                    existing.identity_evidence.append(ev)
            if (c.score + c.identity_score, c.score) > (existing.score + existing.identity_score, existing.score):
                merged = list(existing.merged_sources)
                merged_ev = list(existing.identity_evidence)
                if not c.version and existing.version:
                    c.version = existing.version
                if not c.product_name and existing.product_name:
                    c.product_name = existing.product_name
                if not c.company_name and existing.company_name:
                    c.company_name = existing.company_name
                c.identity_score = max(c.identity_score, existing.identity_score)
                c.merged_sources = merged
                c.identity_evidence = merged_ev
                by_key[key] = c
            else:
                existing.identity_score = max(existing.identity_score, c.identity_score)
                if not existing.version and c.version:
                    existing.version = c.version
                if not existing.product_name and c.product_name:
                    existing.product_name = c.product_name
                if not existing.company_name and c.company_name:
                    existing.company_name = c.company_name
                if existing.confidence == 'medium' and len(existing.merged_sources) >= 2:
                    existing.confidence = 'high'
    result = [by_key[k] for k in order]
    # Layer 4: Deterministic tie-breaking independent of filesystem / shortcut / thread order
    result.sort(
        key=lambda item: (
            -(item.score + item.identity_score),
            -item.identity_score,
            -item.score,
            -(1 if item.confidence == 'high' else 0),
            -len(item.merged_sources),
            item.canonical_key,
        )
    )
    return result


def _match_uninstall_candidates(
    defn: AgentDefinition,
    reg_index: RegistryIndex,
    pe_reader: Callable[[Path], PEVersionInfo],
) -> list[DiscoveryCandidate]:
    all_exes = _all_desktop_exes(defn)
    if not reg_index.uninstall or (not defn.uninstall_names and not all_exes):
        return []
    wanted_names = tuple(n.lower() for n in defn.uninstall_names if n)
    wanted_exes = tuple(e.lower() for e in all_exes if e)
    excludes = tuple(e.lower() for e in defn.exclude_keywords if e)
    out: list[DiscoveryCandidate] = []

    for rec in reg_index.uninstall:
        dname = rec.display_name.lower()
        if excludes and any(ex in dname for ex in excludes):
            continue
        name_hit = any(
            dname == w or dname.startswith(w + ' ') or dname.startswith(w + '-') or w in dname
            for w in wanted_names
        )
        if not name_hit:
            continue

        found_exes: list[Path] = []
        icon_p = clean_registry_path(rec.display_icon)
        if icon_p and icon_p.suffix.lower() == '.exe' and icon_p.is_file():
            if not wanted_exes or icon_p.name.lower() in wanted_exes:
                found_exes.append(icon_p)

        dirs: list[Path] = []
        for raw_field in (rec.install_location, rec.uninstall_string, rec.display_icon):
            p = clean_registry_path(raw_field)
            if not p:
                continue
            cand_dir = p if p.is_dir() else p.parent
            if cand_dir.is_dir() and cand_dir not in dirs:
                dirs.append(cand_dir)

        for d in dirs:
            for exe_name in all_exes:
                c = d / exe_name
                if c.is_file():
                    found_exes.append(c)
                try:
                    for sub in d.glob(f'*/{exe_name}'):
                        if sub.is_file():
                            found_exes.append(sub)
                except OSError:
                    pass

        for exe_p in found_exes:
            ok, conf, pe = verify_desktop_identity(
                exe_p,
                expected_exes=all_exes,
                product_keywords=defn.product_keywords,
                publishers=defn.publishers,
                exclude_keywords=defn.exclude_keywords,
                pe_reader=pe_reader,
            )
            if ok:
                id_score, id_ev = _evaluate_desktop_identity_score(defn, exe_p, pe)
                out.append(DiscoveryCandidate(
                    channel='desktop',
                    path=str(exe_p),
                    source=DiscoverySource.REGISTRY_UNINSTALL.value,
                    score=DESKTOP_SCORES[DiscoverySource.REGISTRY_UNINSTALL.value],
                    identity_score=id_score,
                    identity_evidence=id_ev,
                    confidence=conf,
                    verified=True,
                    product_name=pe.product_name or rec.display_name,
                    company_name=pe.company_name or rec.publisher,
                    file_description=pe.file_description,
                    version=pe.product_version or pe.file_version or rec.display_version,
                    canonical_key=canonical_path_key(exe_p),
                ))
    return out


def _match_app_paths_candidates(
    defn: AgentDefinition,
    reg_index: RegistryIndex,
    pe_reader: Callable[[Path], PEVersionInfo],
) -> list[DiscoveryCandidate]:
    if not reg_index.app_paths or not defn.app_paths_names:
        return []
    all_exes = _all_desktop_exes(defn)
    out: list[DiscoveryCandidate] = []
    for name in defn.app_paths_names:
        for entry in reg_index.app_paths.get(name.lower(), ()):
            p = Path(entry.executable)
            ok, conf, pe = verify_desktop_identity(
                p,
                expected_exes=all_exes,
                product_keywords=defn.product_keywords,
                publishers=defn.publishers,
                exclude_keywords=defn.exclude_keywords,
                pe_reader=pe_reader,
            )
            if ok:
                id_score, id_ev = _evaluate_desktop_identity_score(defn, p, pe)
                out.append(DiscoveryCandidate(
                    channel='desktop',
                    path=str(p),
                    source=DiscoverySource.REGISTRY_APP_PATHS.value,
                    score=DESKTOP_SCORES[DiscoverySource.REGISTRY_APP_PATHS.value],
                    identity_score=id_score,
                    identity_evidence=id_ev,
                    confidence=conf,
                    verified=True,
                    product_name=pe.product_name,
                    company_name=pe.company_name,
                    file_description=pe.file_description,
                    version=pe.product_version or pe.file_version,
                    canonical_key=canonical_path_key(p),
                ))
    return out


def _match_shortcut_candidates(
    defn: AgentDefinition,
    shortcuts: list[ShortcutRecord],
    pe_reader: Callable[[Path], PEVersionInfo],
) -> list[DiscoveryCandidate]:
    all_exes = _all_desktop_exes(defn)
    if not shortcuts or not all_exes:
        return []
    wanted_exes = {e.lower() for e in all_exes}
    keywords = tuple(k.lower() for k in (*defn.shortcut_keywords, defn.display_name, *defn.aliases) if k)
    excludes = tuple(e.lower() for e in defn.exclude_keywords if e)
    out: list[DiscoveryCandidate] = []

    for sc in shortcuts:
        if sc.broken or sc.resolved_exe is None:
            continue
        exe_low = sc.resolved_exe.name.lower()
        name_low = sc.name.lower()
        if excludes and any(ex in name_low for ex in excludes):
            continue
        exe_hit = exe_low in wanted_exes
        kw_hit = any(name_low == k or name_low.startswith(k + ' ') or k in name_low for k in keywords)
        if not exe_hit:
            # Strict rule: never match by shortcut name alone if target exe name doesn't match
            continue
        ok, conf, pe = verify_desktop_identity(
            sc.resolved_exe,
            expected_exes=all_exes,
            product_keywords=defn.product_keywords,
            publishers=defn.publishers,
            exclude_keywords=defn.exclude_keywords,
            pe_reader=pe_reader,
        )
        if not ok:
            continue
        id_score, id_ev = _evaluate_desktop_identity_score(defn, sc.resolved_exe, pe)
        base_score = DESKTOP_SCORES.get(sc.source, 680)
        if kw_hit:
            base_score += 5
        out.append(DiscoveryCandidate(
            channel='desktop',
            path=str(sc.resolved_exe),
            source=sc.source,
            score=base_score,
            identity_score=id_score,
            identity_evidence=id_ev,
            confidence=conf,
            verified=True,
            product_name=pe.product_name,
            company_name=pe.company_name,
            file_description=pe.file_description,
            version=pe.product_version or pe.file_version,
            shortcut_origin=str(sc.lnk_path),
            canonical_key=canonical_path_key(sc.resolved_exe),
        ))
    return out


def _find_bundled_clis(
    defn: AgentDefinition,
    desktop_exe: Path | None,
    desktop_keys: set[str],
    which_fn: Callable[[str], str | None],
) -> list[DiscoveryCandidate]:
    if desktop_exe is None or not defn.bundled_cli_patterns:
        return []
    root = desktop_exe.parent
    if not root.is_dir():
        return []
    out: list[DiscoveryCandidate] = []
    for pattern in defn.bundled_cli_patterns:
        matches: list[Path] = []
        if '*' in pattern:
            try:
                matches = sorted(root.glob(pattern), reverse=True)
            except OSError:
                matches = []
        else:
            cand = root / pattern
            if cand.is_file():
                matches = [cand]
        for m in matches:
            if not m.is_file():
                continue
            valid, req_rt, has_rt, _reason = check_cli_candidate(m, desktop_paths=desktop_keys, which_fn=which_fn)
            if not valid:
                continue
            out.append(DiscoveryCandidate(
                channel='cli',
                path=str(m),
                source=DiscoverySource.BUNDLED_CLI.value,
                score=CLI_SCORES[DiscoverySource.BUNDLED_CLI.value],
                confidence='high',
                verified=True,
                runtime_required=req_rt,
                runtime_available=has_rt,
                canonical_key=canonical_path_key(m),
            ))
    return out


def _compute_stats(installations: dict[str, AgentInstallation], supported_count: int) -> dict[str, int]:
    returned = len(installations)
    dual = 0
    desk_only = 0
    cli_only = 0
    running_agents = 0
    running_channels = 0
    invalid_manual = 0
    pending_cands = 0

    portable_count = 0
    manual_override_count = 0
    issue_count = 0
    for inst in installations.values():
        if inst.has_desktop and inst.has_cli:
            dual += 1
        elif inst.has_desktop:
            desk_only += 1
        elif inst.has_cli:
            cli_only += 1

        if inst.running_desktop or inst.running_cli:
            running_agents += 1
        if inst.running_desktop:
            running_channels += 1
        if inst.running_cli:
            running_channels += 1

        if inst.manual_invalid.get('desktop') or inst.manual_invalid.get('cli'):
            invalid_manual += 1
        if inst.portable_installation:
            portable_count += 1
        if inst.manual_override.get('desktop') or inst.manual_override.get('cli'):
            manual_override_count += 1
        if inst.discovery_issues:
            issue_count += 1
        if not inst.installed and any(
            c.confidence == 'low' for c in inst.desktop_candidates + inst.cli_candidates
        ):
            pending_cands += 1

    installed_agents = desk_only + cli_only + dual
    installed_desktop = desk_only + dual
    installed_cli = cli_only + dual
    installed_channels = installed_desktop + installed_cli
    unavailable = max(0, supported_count - installed_agents)

    return {
        'supported_agents': supported_count,
        'returned_agents': returned,
        'installed_agents': installed_agents,
        'installed_desktop': installed_desktop,
        'installed_cli': installed_cli,
        'dual_channel_agents': dual,
        'desktop_only': desk_only,
        'cli_only': cli_only,
        'installed_channels': installed_channels,
        'running_agents': running_agents,
        'running_channels': running_channels,
        'unavailable_agents': unavailable,
        'invalid_manual_paths': invalid_manual,
        'pending_candidates': pending_cands,
        'supportedCount': supported_count,
        'returnedCount': returned,
        'installedCount': installed_agents,
        'hasDesktopCount': installed_desktop,
        'hasCliCount': installed_cli,
        'bothInstalledCount': dual,
        'desktopOnlyCount': desk_only,
        'cliOnlyCount': cli_only,
        'notInstalledCount': unavailable,
        'portableCount': portable_count,
        'manualOverrideCount': manual_override_count,
        'issueCount': issue_count,
    }


def _detect_path_drift(proc_dirs: list[str], user_dirs: list[str], sys_dirs: list[str]) -> str:
    if not (user_dirs or sys_dirs):
        return ''
    proc_set = {os.path.normcase(os.path.normpath(d)) for d in proc_dirs if d}
    missing_reg = []
    for d in (*user_dirs, *sys_dirs):
        norm = os.path.normcase(os.path.normpath(d))
        if norm and norm not in proc_set and Path(d).is_dir():
            missing_reg.append(d)
    if missing_reg:
        return f'当前进程 PATH 缺少 {len(missing_reg)} 个注册表 PATH 目录（已自动通过注册表补偿发现，未修改系统环境）'
    return ''


def discover_all(
    *,
    home: Path | None = None,
    local_app: Path | None = None,
    roaming: Path | None = None,
    program_files: Path | None = None,
    config: DiscoveryConfig | None = None,
    catalog: tuple[AgentDefinition, ...] | None = None,
    registry_index: RegistryIndex | None = None,
    shortcuts: list[ShortcutRecord] | None = None,
    running_processes: list[RunningProcessInfo] | None = None,
    package_check: Callable[[str], MsixPackageInfo] = query_msix_package,
    pe_reader: Callable[[Path], PEVersionInfo] = read_pe_version_info,
    process_path: str | None = None,
    use_cache: bool = True,
    save_cache: bool = True,
    cancel_event: threading.Event | None = None,
    target_agent_id: str | None = None,
    generation: int = 0,
) -> DiscoveryResult:
    """Execute unified multi-source discovery across all configured sources in a single pass."""
    t0 = time.perf_counter()
    home = home or Path.home()
    local_app = local_app or Path(os.environ.get('LOCALAPPDATA') or (home / 'AppData/Local'))
    roaming = roaming or Path(os.environ.get('APPDATA') or (home / 'AppData/Roaming'))
    program_files = program_files or Path(os.environ.get('ProgramFiles') or r'C:\Program Files')

    try:
        is_real_home = home.resolve() == Path.home().resolve()
    except OSError:
        is_real_home = True

    cfg = config if config is not None else load_discovery_config(home)
    src_on = cfg.sources
    defs = catalog if catalog is not None else build_agent_catalog()
    if target_agent_id:
        defs_to_scan = tuple(d for d in defs if d.agent_id == target_agent_id)
    else:
        defs_to_scan = defs

    # 1. Single-pass index construction (zero per-agent redundant scans)
    if registry_index is None:
        if is_real_home and (src_on.get('windows_registry', True) or src_on.get('cli_env_path', True)):
            registry_index = build_registry_index(
                include_uninstall=src_on.get('windows_registry', True),
                include_path=src_on.get('cli_env_path', True),
            )
        else:
            registry_index = RegistryIndex()

    if shortcuts is None:
        shortcuts = []
        if is_real_home:
            if src_on.get('desktop_shortcuts', True):
                shortcuts.extend(scan_shortcuts_in_dirs(
                    desktop_shortcut_dirs(home, use_known_folders=True),
                    source=DiscoverySource.SHORTCUT_DESKTOP.value,
                    max_depth=2,
                ))
            if src_on.get('start_menu_shortcuts', True):
                shortcuts.extend(scan_shortcuts_in_dirs(
                    start_menu_shortcut_dirs(home, roaming),
                    source=DiscoverySource.SHORTCUT_START_MENU.value,
                    max_depth=3,
                ))

    if running_processes is None:
        if is_real_home and src_on.get('running_processes', True):
            running_processes = snapshot_running_processes()
        else:
            running_processes = []
    running_map = running_exe_map(running_processes)

    # Split PATH sources cleanly for exact diagnostics
    raw_proc_path = os.environ.get('PATH', '') if process_path is None else process_path
    proc_dirs = [p.strip().strip('"') for p in raw_proc_path.split(os.pathsep) if p.strip()]
    user_reg_dirs = list(registry_index.user_path) if src_on.get('cli_env_path', True) else []
    sys_reg_dirs = list(registry_index.system_path) if src_on.get('cli_env_path', True) else []
    pkg_dirs = package_manager_dirs(home, local_app, roaming) if src_on.get('package_managers', True) else []
    all_runtime_dirs = proc_dirs + user_reg_dirs + sys_reg_dirs + pkg_dirs
    dir_index = _DirExeIndex()

    def runtime_which(cmd: str) -> str | None:
        hit = _which_in_dirs(cmd, all_runtime_dirs, dir_index)
        return str(hit) if hit else None

    # Portable custom search folders (single pass for all agents)
    portable_summary = scan_portable_directories(
        cfg.scan_dirs,
        defs_to_scan,
        excluded_dir_names=cfg.excluded_dir_names,
        cancel_event=cancel_event,
        pe_reader=pe_reader,
    )
    portable_by_agent: dict[str, list[PortableMatch]] = {}
    for m in portable_summary.matches:
        portable_by_agent.setdefault(m.agent_id, []).append(m)

    # Load previous discovery cache for history fallback (always re-verified!)
    cached_entries = load_discovery_cache(home) if (use_cache and src_on.get('history_cache', True)) else {}
    cache_hits = 0
    new_cache_entries: dict[str, dict[str, Any]] = dict(cached_entries)
    manual_cli_keys = {
        canonical_path_key(expand_local_path(p, home))
        for p in cfg.manual_cli_paths.values()
        if str(p or '').strip()
    }

    installations: dict[str, AgentInstallation] = {}
    now_ts = time.time()

    for defn in defs_to_scan:
        if cancel_event and cancel_event.is_set():
            break
        aid = defn.agent_id
        all_desk_exes = _all_desktop_exes(defn)
        overlapping_exe = _has_overlapping_desktop_cli_exe(defn)
        desk_cands: list[DiscoveryCandidate] = []
        cli_cands: list[DiscoveryCandidate] = []
        issues: list[DiscoveryIssue] = []

        # ----------------- DESKTOP CANDIDATES -----------------
        manual_desk_raw = cfg.manual_desktop_paths.get(aid, '').strip()
        manual_desk_valid = False
        manual_desk_invalid = False
        manual_desk_status = ''
        if manual_desk_raw:
            mp = expand_local_path(manual_desk_raw, home)
            outcome = validate_manual_path(
                aid,
                'desktop',
                mp,
                defn=defn,
                pe_reader=pe_reader,
                allow_confirmed=manual_confirmation_matches(cfg, aid, 'desktop', mp),
                manual_cli_keys=manual_cli_keys,
            )
            if outcome.ok:
                pe = outcome.pe_info
                id_score, id_ev = _evaluate_desktop_identity_score(defn, mp, pe)
                desk_cands.append(DiscoveryCandidate(
                    channel='desktop',
                    path=str(mp),
                    source=DiscoverySource.MANUAL.value,
                    score=DESKTOP_SCORES[DiscoverySource.MANUAL.value],
                    identity_score=id_score,
                    identity_evidence=['manual_override', *id_ev],
                    confidence=outcome.confidence,
                    verified=outcome.verified,
                    product_name=pe.product_name,
                    company_name=pe.company_name,
                    file_description=pe.file_description,
                    version=pe.product_version or pe.file_version,
                    canonical_key=canonical_path_key(mp),
                ))
                manual_desk_valid = True
                manual_desk_status = outcome.validation_status
            else:
                manual_desk_invalid = True
                manual_desk_status = outcome.validation_status
                issues.append(DiscoveryIssue(
                    code=f'manual_desktop_{outcome.validation_status}',
                    severity='warning',
                    message=outcome.error_message or f'手动指定的桌面端路径无效：{manual_desk_raw}',
                    channel='desktop',
                    path=manual_desk_raw,
                    source=DiscoverySource.MANUAL.value,
                ))

        # MSIX / AppX
        msix_info = MsixPackageInfo(package_family=defn.package_family, installed=False)
        if defn.package_family and src_on.get('msix', True):
            msix_info = package_check(defn.package_family)
            if msix_info.installed:
                msix_exe = ''
                if msix_info.install_location:
                    loc = Path(msix_info.install_location)
                    for ename in all_desk_exes:
                        cand = loc / ename
                        if cand.is_file():
                            msix_exe = str(cand)
                            break
                        # Check nested app/ subdir
                        if (loc / 'app' / ename).is_file():
                            msix_exe = str(loc / 'app' / ename)
                            break
                desk_cands.append(DiscoveryCandidate(
                    channel='desktop',
                    path=msix_exe or msix_info.install_location or f'msix://{msix_info.package_family}',
                    source=DiscoverySource.MSIX.value,
                    score=DESKTOP_SCORES[DiscoverySource.MSIX.value],
                    identity_score=60,
                    identity_evidence=[f'msix_package:{defn.package_family}'],
                    confidence='high',
                    verified=True,
                    product_name=defn.display_name,
                    version=msix_info.version,
                    package_identity=msix_info.package_full_name or msix_info.package_family,
                    canonical_key=canonical_path_key(msix_exe) if msix_exe else f'msix:{defn.package_family.lower()}',
                ))

        # Windows Uninstall & App Paths Registry
        if src_on.get('windows_registry', True):
            desk_cands.extend(_match_uninstall_candidates(defn, registry_index, pe_reader))
            desk_cands.extend(_match_app_paths_candidates(defn, registry_index, pe_reader))

        # Environment override & Default installation paths
        if src_on.get('default_paths', True):
            default_paths: list[Path] = []
            if defn.env_exe_override:
                ov = os.environ.get(defn.env_exe_override, '').strip()
                if ov:
                    default_paths.append(expand_local_path(ov, home))
            if defn.env_root_override:
                ov_r = os.environ.get(defn.env_root_override, '').strip()
                if ov_r:
                    root_p = expand_local_path(ov_r, home)
                    for ename in all_desk_exes:
                        default_paths.append(root_p / ename)
                        default_paths.append(root_p / Path(ename).stem / ename)
            for tpl in defn.default_desktop_rel:
                default_paths.append(expand_template_path(
                    tpl, home=home, local_app=local_app, roaming=roaming, program_files=program_files
                ))
            for dp in default_paths:
                if not dp.is_file():
                    continue
                ok, conf, pe = verify_desktop_identity(
                    dp,
                    expected_exes=all_desk_exes,
                    product_keywords=defn.product_keywords,
                    publishers=defn.publishers,
                    exclude_keywords=defn.exclude_keywords,
                    pe_reader=pe_reader,
                )
                if ok and not (overlapping_exe and is_likely_cli_only_path(dp, pe_info=pe, manual_cli_keys=manual_cli_keys)):
                    id_score, id_ev = _evaluate_desktop_identity_score(defn, dp, pe)
                    desk_cands.append(DiscoveryCandidate(
                        channel='desktop',
                        path=str(dp),
                        source=DiscoverySource.DEFAULT_PATH.value,
                        score=DESKTOP_SCORES[DiscoverySource.DEFAULT_PATH.value],
                        identity_score=id_score,
                        identity_evidence=id_ev,
                        confidence=conf,
                        verified=True,
                        product_name=pe.product_name,
                        company_name=pe.company_name,
                        file_description=pe.file_description,
                        version=pe.product_version or pe.file_version,
                        canonical_key=canonical_path_key(dp),
                    ))

        # Desktop & Start Menu Shortcuts
        if src_on.get('desktop_shortcuts', True) or src_on.get('start_menu_shortcuts', True):
            allowed_sc = [
                s for s in shortcuts
                if (s.source == DiscoverySource.SHORTCUT_DESKTOP.value and src_on.get('desktop_shortcuts', True))
                or (s.source == DiscoverySource.SHORTCUT_START_MENU.value and src_on.get('start_menu_shortcuts', True))
            ]
            desk_cands.extend(_match_shortcut_candidates(defn, allowed_sc, pe_reader))

        # Running Desktop Processes
        if src_on.get('running_processes', True):
            known_desk_keys = {c.canonical_key for c in desk_cands if c.canonical_key}
            for pname in defn.desktop_process_names:
                for ppath in running_map.get(pname.lower(), ()):
                    ok, conf, pe = verify_desktop_identity(
                        ppath,
                        expected_exes=all_desk_exes or defn.desktop_process_names,
                        product_keywords=defn.product_keywords,
                        publishers=defn.publishers,
                        exclude_keywords=defn.exclude_keywords,
                        pe_reader=pe_reader,
                    )
                    if not ok:
                        continue
                    pkey = canonical_path_key(ppath)
                    if overlapping_exe:
                        if is_likely_cli_only_path(ppath, pe_info=pe, manual_cli_keys=manual_cli_keys):
                            continue
                        # For overlapping Desktop/CLI exe names (e.g. claude.exe), a bare running process
                        # must show Desktop bundle structure, explicit non-CLI Desktop PE identity, or match
                        # an already-known Desktop installation.
                        has_desktop_evidence = (
                            pkey in known_desk_keys
                            or has_desktop_bundle_structure(ppath)
                            or bool(pe.product_name and 'cli' not in pe.product_name.lower() and 'code' not in pe.product_name.lower())
                        )
                        if not has_desktop_evidence:
                            continue
                    id_score, id_ev = _evaluate_desktop_identity_score(defn, ppath, pe)
                    desk_cands.append(DiscoveryCandidate(
                        channel='desktop',
                        path=str(ppath),
                        source=DiscoverySource.RUNNING_PROCESS.value,
                        score=DESKTOP_SCORES[DiscoverySource.RUNNING_PROCESS.value],
                        identity_score=id_score,
                        identity_evidence=id_ev,
                        confidence=conf,
                        verified=True,
                        product_name=pe.product_name,
                        company_name=pe.company_name,
                        file_description=pe.file_description,
                        version=pe.product_version or pe.file_version,
                        canonical_key=pkey,
                    ))

        # Custom Portable Scan Directories
        for pm in portable_by_agent.get(aid, ()):
            if pm.channel == 'desktop':
                if overlapping_exe and is_likely_cli_only_path(pm.path, pe_info=pm.pe_info, manual_cli_keys=manual_cli_keys):
                    continue
                id_score, id_ev = _evaluate_desktop_identity_score(defn, pm.path, pm.pe_info)
                desk_cands.append(DiscoveryCandidate(
                    channel='desktop',
                    path=str(pm.path),
                    source=DiscoverySource.CUSTOM_SCAN_DIR.value,
                    score=DESKTOP_SCORES[DiscoverySource.CUSTOM_SCAN_DIR.value],
                    identity_score=id_score,
                    identity_evidence=id_ev,
                    confidence=pm.confidence,
                    verified=True,
                    product_name=pm.pe_info.product_name,
                    company_name=pm.pe_info.company_name,
                    file_description=pm.pe_info.file_description,
                    version=pm.pe_info.product_version or pm.pe_info.file_version,
                    canonical_key=canonical_path_key(pm.path),
                    portable=True,
                ))

        # History Cache (ALWAYS re-verified on disk!)
        if src_on.get('history_cache', True) and aid in cached_entries:
            cached_desk, unchanged = verify_cached_path(cached_entries[aid], 'desktop')
            if cached_desk is not None:
                ok, conf, pe = verify_desktop_identity(
                    cached_desk,
                    expected_exes=all_desk_exes,
                    product_keywords=defn.product_keywords,
                    publishers=defn.publishers,
                    exclude_keywords=defn.exclude_keywords,
                    pe_reader=pe_reader,
                )
                if ok and not (overlapping_exe and is_likely_cli_only_path(cached_desk, pe_info=pe, manual_cli_keys=manual_cli_keys)):
                    cache_hits += 1
                    id_score, id_ev = _evaluate_desktop_identity_score(defn, cached_desk, pe)
                    desk_cands.append(DiscoveryCandidate(
                        channel='desktop',
                        path=str(cached_desk),
                        source=DiscoverySource.HISTORY_CACHE.value,
                        score=DESKTOP_SCORES[DiscoverySource.HISTORY_CACHE.value],
                        identity_score=id_score,
                        identity_evidence=id_ev,
                        confidence=conf,
                        verified=True,
                        product_name=pe.product_name or str(cached_entries[aid].get('product_name') or ''),
                        company_name=pe.company_name,
                        version=pe.product_version or pe.file_version or str(cached_entries[aid].get('desktop_version') or ''),
                        canonical_key=canonical_path_key(cached_desk),
                    ))

        desk_cands = _dedup_candidates(desk_cands)

        # Select winning desktop candidate (respecting manual invalid rule & preferred instance)
        chosen_desk: DiscoveryCandidate | None = None
        if manual_desk_invalid:
            # Never silently switch away from an explicit invalid manual override!
            chosen_desk = None
        elif desk_cands:
            pref_desk = (cfg.preferred_instances.get(aid) or {}).get('desktop', '')
            if pref_desk and not manual_desk_valid:
                pref_key = canonical_path_key(pref_desk)
                chosen_desk = next((c for c in desk_cands if c.canonical_key == pref_key), desk_cands[0])
            else:
                chosen_desk = desk_cands[0]

        desktop_keys = {c.canonical_key for c in desk_cands if c.canonical_key and not c.canonical_key.startswith('msix:')}
        chosen_desk_path = (
            Path(chosen_desk.path)
            if (chosen_desk and chosen_desk.path and not chosen_desk.path.startswith('msix://') and Path(chosen_desk.path).is_file())
            else None
        )

        # ----------------- CLI CANDIDATES -----------------
        manual_cli_raw = cfg.manual_cli_paths.get(aid, '').strip()
        manual_cli_valid = False
        manual_cli_invalid = False
        manual_cli_status = ''
        if manual_cli_raw:
            mp = expand_local_path(manual_cli_raw, home)
            outcome = validate_manual_path(
                aid,
                'cli',
                mp,
                defn=defn,
                desktop_paths=desktop_keys,
                pe_reader=pe_reader,
                which_fn=runtime_which,
                allow_confirmed=manual_confirmation_matches(cfg, aid, 'cli', mp, which_fn=runtime_which),
            )
            if outcome.ok:
                cli_cands.append(DiscoveryCandidate(
                    channel='cli',
                    path=str(mp),
                    source=DiscoverySource.MANUAL.value,
                    score=CLI_SCORES[DiscoverySource.MANUAL.value],
                    confidence=outcome.confidence,
                    verified=outcome.verified,
                    runtime_required=outcome.runtime_required,
                    runtime_available=outcome.runtime_available,
                    canonical_key=canonical_path_key(mp),
                ))
                manual_cli_valid = True
                manual_cli_status = outcome.validation_status
            else:
                manual_cli_invalid = True
                manual_cli_status = outcome.validation_status
                issues.append(DiscoveryIssue(
                    code=f'manual_cli_{outcome.validation_status}',
                    severity='warning',
                    message=outcome.error_message or f'手动指定的 CLI 路径无效：{manual_cli_raw}',
                    channel='cli',
                    path=manual_cli_raw,
                    source=DiscoverySource.MANUAL.value,
                ))

        # Bundled CLI derived dynamically from actual resolved desktop_exe.parent
        cli_cands.extend(_find_bundled_clis(defn, chosen_desk_path, desktop_keys, runtime_which))

        # Process PATH / User Registry PATH / System Registry PATH / Package Manager bins
        if src_on.get('cli_env_path', True):
            for cmd in defn.cli_commands:
                hit_proc = _which_in_dirs(cmd, proc_dirs, dir_index)
                if hit_proc:
                    valid, req_rt, has_rt, _ = check_cli_candidate(hit_proc, desktop_paths=desktop_keys, which_fn=runtime_which, defn=defn)
                    if valid:
                        cli_cands.append(DiscoveryCandidate(
                            channel='cli', path=str(hit_proc), source=DiscoverySource.PROCESS_PATH.value,
                            score=CLI_SCORES[DiscoverySource.PROCESS_PATH.value], confidence='high', verified=True,
                            runtime_required=req_rt, runtime_available=has_rt, canonical_key=canonical_path_key(hit_proc),
                        ))
                hit_user = _which_in_dirs(cmd, user_reg_dirs, dir_index)
                if hit_user:
                    valid, req_rt, has_rt, _ = check_cli_candidate(hit_user, desktop_paths=desktop_keys, which_fn=runtime_which, defn=defn)
                    if valid:
                        cli_cands.append(DiscoveryCandidate(
                            channel='cli', path=str(hit_user), source=DiscoverySource.REGISTRY_USER_PATH.value,
                            score=CLI_SCORES[DiscoverySource.REGISTRY_USER_PATH.value], confidence='high', verified=True,
                            runtime_required=req_rt, runtime_available=has_rt, canonical_key=canonical_path_key(hit_user),
                        ))
                hit_sys = _which_in_dirs(cmd, sys_reg_dirs, dir_index)
                if hit_sys:
                    valid, req_rt, has_rt, _ = check_cli_candidate(hit_sys, desktop_paths=desktop_keys, which_fn=runtime_which, defn=defn)
                    if valid:
                        cli_cands.append(DiscoveryCandidate(
                            channel='cli', path=str(hit_sys), source=DiscoverySource.REGISTRY_SYSTEM_PATH.value,
                            score=CLI_SCORES[DiscoverySource.REGISTRY_SYSTEM_PATH.value], confidence='high', verified=True,
                            runtime_required=req_rt, runtime_available=has_rt, canonical_key=canonical_path_key(hit_sys),
                        ))

        if src_on.get('package_managers', True):
            for cmd in defn.cli_commands:
                hit_pkg = _which_in_dirs(cmd, pkg_dirs, dir_index)
                if hit_pkg:
                    valid, req_rt, has_rt, _ = check_cli_candidate(hit_pkg, desktop_paths=desktop_keys, which_fn=runtime_which, defn=defn)
                    if valid:
                        cli_cands.append(DiscoveryCandidate(
                            channel='cli', path=str(hit_pkg), source=DiscoverySource.PACKAGE_MANAGER.value,
                            score=CLI_SCORES[DiscoverySource.PACKAGE_MANAGER.value], confidence='high', verified=True,
                            runtime_required=req_rt, runtime_available=has_rt, canonical_key=canonical_path_key(hit_pkg),
                        ))

        # App Execution Aliases (WindowsApps)
        if src_on.get('msix', True) and defn.cli_commands:
            alias_p = find_app_execution_alias(defn.cli_commands, local_app=local_app)
            if alias_p is not None:
                cli_cands.append(DiscoveryCandidate(
                    channel='cli', path=str(alias_p), source=DiscoverySource.APP_EXECUTION_ALIAS.value,
                    score=CLI_SCORES[DiscoverySource.APP_EXECUTION_ALIAS.value], confidence='high', verified=True,
                    canonical_key=canonical_path_key(alias_p),
                ))

        # Default CLI paths
        if src_on.get('default_paths', True):
            for tpl in defn.default_cli_rel:
                cp = expand_template_path(
                    tpl, home=home, local_app=local_app, roaming=roaming, program_files=program_files
                )
                valid, req_rt, has_rt, _ = check_cli_candidate(cp, desktop_paths=desktop_keys, which_fn=runtime_which, defn=defn)
                if valid:
                    cli_cands.append(DiscoveryCandidate(
                        channel='cli', path=str(cp), source=DiscoverySource.DEFAULT_PATH.value,
                        score=CLI_SCORES[DiscoverySource.DEFAULT_PATH.value], confidence='high', verified=True,
                        runtime_required=req_rt, runtime_available=has_rt, canonical_key=canonical_path_key(cp),
                    ))

        # Running CLI processes
        if src_on.get('running_processes', True):
            for pname in defn.cli_process_names:
                for ppath in running_map.get(pname.lower(), ()):
                    valid, req_rt, has_rt, _ = check_cli_candidate(ppath, desktop_paths=desktop_keys, which_fn=runtime_which, defn=defn)
                    if valid:
                        cli_cands.append(DiscoveryCandidate(
                            channel='cli', path=str(ppath), source=DiscoverySource.RUNNING_PROCESS.value,
                            score=CLI_SCORES[DiscoverySource.RUNNING_PROCESS.value], confidence='high', verified=True,
                            runtime_required=req_rt, runtime_available=has_rt, canonical_key=canonical_path_key(ppath),
                        ))

        # Custom Scan Dirs CLI
        for pm in portable_by_agent.get(aid, ()):
            if pm.channel == 'cli':
                valid, req_rt, has_rt, _ = check_cli_candidate(pm.path, desktop_paths=desktop_keys, which_fn=runtime_which, defn=defn)
                if valid:
                    cli_cands.append(DiscoveryCandidate(
                        channel='cli', path=str(pm.path), source=DiscoverySource.CUSTOM_SCAN_DIR.value,
                        score=CLI_SCORES[DiscoverySource.CUSTOM_SCAN_DIR.value], confidence='high', verified=True,
                        runtime_required=req_rt, runtime_available=has_rt, canonical_key=canonical_path_key(pm.path),
                        portable=True,
                    ))

        # History Cache CLI (ALWAYS re-verified on disk!)
        if src_on.get('history_cache', True) and aid in cached_entries:
            cached_cli, _ = verify_cached_path(cached_entries[aid], 'cli')
            if cached_cli is not None:
                valid, req_rt, has_rt, _ = check_cli_candidate(cached_cli, desktop_paths=desktop_keys, which_fn=runtime_which, defn=defn)
                if valid:
                    cache_hits += 1
                    cli_cands.append(DiscoveryCandidate(
                        channel='cli', path=str(cached_cli), source=DiscoverySource.HISTORY_CACHE.value,
                        score=CLI_SCORES[DiscoverySource.HISTORY_CACHE.value], confidence='high', verified=True,
                        runtime_required=req_rt, runtime_available=has_rt, canonical_key=canonical_path_key(cached_cli),
                    ))

        cli_cands = _dedup_candidates(cli_cands)

        chosen_cli: DiscoveryCandidate | None = None
        if manual_cli_invalid:
            chosen_cli = None
        elif cli_cands:
            pref_cli = (cfg.preferred_instances.get(aid) or {}).get('cli', '')
            if pref_cli and not manual_cli_valid:
                pref_key = canonical_path_key(pref_cli)
                chosen_cli = next((c for c in cli_cands if c.canonical_key == pref_key), cli_cands[0])
            else:
                chosen_cli = cli_cands[0]

        # ----------------- ASSEMBLE INSTALLATION -----------------
        has_desktop = chosen_desk is not None
        has_cli = chosen_cli is not None
        installed = has_desktop or has_cli

        # Dynamic display name (e.g. Windsurf -> Devin Desktop when Devin.exe is active)
        display_name = defn.display_name
        if chosen_desk_path and defn.dynamic_display_by_exe:
            exe_low = chosen_desk_path.name.lower()
            for match_exe, dyn_label in defn.dynamic_display_by_exe:
                if exe_low == match_exe.lower():
                    display_name = dyn_label
                    break

        # Running status separation (desktop vs CLI, path-aware & multi-process Electron safe)
        desk_running = False
        cli_running = False
        desk_proc_low = {x.lower() for x in defn.desktop_process_names}
        cli_proc_low = {x.lower() for x in defn.cli_process_names}
        shared_proc_names = desk_proc_low & cli_proc_low
        chosen_desk_key = chosen_desk.canonical_key if chosen_desk else ''
        chosen_cli_key = chosen_cli.canonical_key if chosen_cli else ''
        desk_root_key = canonical_path_key(chosen_desk_path.parent) if chosen_desk_path else (
            canonical_path_key(msix_info.install_location) if (chosen_desk and msix_info.install_location) else ''
        )

        if has_desktop:
            for proc in running_processes:
                pname_low = proc.exe_name.lower()
                if pname_low not in desk_proc_low:
                    continue
                if proc.exe_path is not None:
                    pkey = canonical_path_key(proc.exe_path)
                    if chosen_cli_key and pkey == chosen_cli_key:
                        continue
                    if chosen_desk_key and pkey == chosen_desk_key:
                        desk_running = True
                        break
                    if desk_root_key and (pkey == desk_root_key or pkey.startswith(desk_root_key + os.sep)):
                        desk_running = True
                        break
                else:
                    # Inaccessible process path (e.g. elevated process): only attribute if name is desktop-only
                    if pname_low not in shared_proc_names:
                        desk_running = True
                        break

        if has_cli:
            for proc in running_processes:
                pname_low = proc.exe_name.lower()
                if pname_low not in cli_proc_low:
                    continue
                if proc.exe_path is not None:
                    pkey = canonical_path_key(proc.exe_path)
                    if chosen_desk_key and pkey == chosen_desk_key:
                        continue
                    if chosen_cli_key and pkey == chosen_cli_key:
                        cli_running = True
                        break
                    if pname_low not in shared_proc_names:
                        cli_running = True
                        break
                else:
                    if pname_low not in shared_proc_names:
                        cli_running = True
                        break

        # Validation statuses
        if manual_desk_invalid:
            desk_status = manual_desk_status or ValidationStatus.PATH_INVALID.value
        elif has_desktop:
            if manual_desk_valid and manual_desk_status:
                desk_status = manual_desk_status
            else:
                desk_status = ValidationStatus.VERIFIED.value if chosen_desk.confidence == 'high' else ValidationStatus.VALID_UNVERIFIED.value
        else:
            desk_status = ValidationStatus.NOT_FOUND.value

        cli_req = chosen_cli.runtime_required if chosen_cli else ''
        cli_rt_ok = chosen_cli.runtime_available if chosen_cli else True
        if manual_cli_invalid:
            cli_status = manual_cli_status or ValidationStatus.PATH_INVALID.value
        elif has_cli:
            if not cli_rt_ok:
                cli_status = ValidationStatus.MISSING_RUNTIME.value
                issues.append(DiscoveryIssue(
                    code='cli_missing_runtime',
                    severity='warning',
                    message=f'已发现 CLI，但运行依赖缺失：{cli_req}',
                    channel='cli',
                    path=chosen_cli.path,
                    source=chosen_cli.source,
                ))
            elif manual_cli_valid and manual_cli_status:
                cli_status = manual_cli_status
            else:
                cli_status = ValidationStatus.VERIFIED.value
        else:
            cli_status = ValidationStatus.NOT_FOUND.value

        if manual_desk_invalid and not installed:
            overall_status = desk_status
        elif manual_cli_invalid and not installed:
            overall_status = cli_status
        elif has_cli and not cli_rt_ok and not has_desktop:
            overall_status = ValidationStatus.MISSING_RUNTIME.value
        elif installed:
            if (has_desktop and desk_status == ValidationStatus.VERIFIED.value) or (has_cli and cli_status == ValidationStatus.VERIFIED.value):
                overall_status = ValidationStatus.VERIFIED.value
            else:
                overall_status = ValidationStatus.VALID_UNVERIFIED.value
        else:
            overall_status = ValidationStatus.NOT_FOUND.value

        install_root = ''
        if chosen_desk_path:
            install_root = str(chosen_desk_path.parent)
        elif chosen_desk and chosen_desk.package_identity and msix_info.install_location:
            install_root = msix_info.install_location
        elif chosen_cli and chosen_cli.path:
            install_root = str(Path(chosen_cli.path).parent)

        portable_flag = bool(
            (chosen_desk and (chosen_desk.portable or chosen_desk.source == DiscoverySource.CUSTOM_SCAN_DIR.value))
            or (chosen_cli and (chosen_cli.portable or chosen_cli.source == DiscoverySource.CUSTOM_SCAN_DIR.value))
        )

        desk_resolved = ResolvedExecutable(
            path=chosen_desk.path if chosen_desk else '',
            source=chosen_desk.source if chosen_desk else '',
            version=chosen_desk.version if chosen_desk else '',
            confidence=chosen_desk.confidence if chosen_desk else 'high',
            validation_status=desk_status,
            package_identity=chosen_desk.package_identity if chosen_desk else '',
            is_manual=manual_desk_valid,
            manual_path_invalid=manual_desk_invalid,
            installation_root=install_root if has_desktop else '',
            portable=bool(chosen_desk and chosen_desk.portable),
        )
        cli_resolved = ResolvedExecutable(
            path=chosen_cli.path if chosen_cli else '',
            source=chosen_cli.source if chosen_cli else '',
            version=chosen_cli.version if chosen_cli else '',
            confidence=chosen_cli.confidence if chosen_cli else 'high',
            validation_status=cli_status,
            runtime_required=cli_req,
            runtime_available=cli_rt_ok,
            is_manual=manual_cli_valid,
            manual_path_invalid=manual_cli_invalid,
            installation_root=str(Path(chosen_cli.path).parent) if (chosen_cli and chosen_cli.path) else '',
            portable=bool(chosen_cli and chosen_cli.portable),
        )

        inst = AgentInstallation(
            agent_id=aid,
            display_name=display_name,
            product_name=(chosen_desk.product_name if chosen_desk and chosen_desk.product_name else display_name),
            aliases=defn.aliases,
            builtin=defn.builtin,
            installed=installed,
            has_desktop=has_desktop,
            has_cli=has_cli,
            desktop_exe=(chosen_desk.path if chosen_desk and not chosen_desk.path.startswith('msix://') else ''),
            cli_exe=(chosen_cli.path if chosen_cli else ''),
            desktop_source=(chosen_desk.source if chosen_desk else ''),
            cli_source=(chosen_cli.source if chosen_cli else ''),
            desktop_version=(chosen_desk.version if chosen_desk else ''),
            cli_version=(chosen_cli.version if chosen_cli else ''),
            installation_root=install_root,
            package_identity=(chosen_desk.package_identity if chosen_desk else ''),
            desktop_candidates=desk_cands,
            cli_candidates=cli_cands,
            validation_status=overall_status,
            desktop_status=desk_status,
            cli_status=cli_status,
            confidence=(chosen_desk.confidence if chosen_desk else chosen_cli.confidence if chosen_cli else 'high'),
            last_verified=now_ts,
            discovery_issues=issues,
            manual_override={'desktop': manual_desk_valid, 'cli': manual_cli_valid},
            manual_invalid={'desktop': manual_desk_invalid, 'cli': manual_cli_invalid},
            portable_installation=portable_flag,
            running_desktop=desk_running,
            running_cli=cli_running,
            cli_runtime_required=cli_req,
            cli_runtime_available=cli_rt_ok,
            desktop_resolved=desk_resolved,
            cli_resolved=cli_resolved,
            source_kind=defn.source_kind,
        )
        installations[aid] = inst

    # Cross-agent desktop executable conflict resolution:
    # Ensure two distinct non-manual agents never accidentally select the exact same Desktop EXE.
    _resolve_cross_agent_desktop_conflicts(installations, {d.agent_id: d for d in defs_to_scan})

    # Update cache entries for verified disk paths (after conflict resolution; never cache missing files)
    if save_cache and not (cancel_event and cancel_event.is_set()):
        _persist_discovery_cache(installations, home=home, base_entries=new_cache_entries, now_ts=now_ts)

    # Update scan_dir metadata in memory (caller persists scan stats separately from user config)
    path_drift = _detect_path_drift(proc_dirs, user_reg_dirs, sys_reg_dirs)
    stats = _compute_stats(installations, supported_count=len(defs))
    duration_ms = (time.perf_counter() - t0) * 1000.0
    return DiscoveryResult(
        installations=installations,
        stats=stats,
        scanned_at=now_ts,
        duration_ms=duration_ms,
        path_drift_warning=path_drift,
        scan_dir_results=portable_summary.dir_reports,
        cache_hits=cache_hits,
        generation=generation,
        config_revision=int(getattr(cfg, 'config_revision', 0)),
    )


def _resolve_cross_agent_desktop_conflicts(
    installations: dict[str, AgentInstallation],
    defs_map: dict[str, AgentDefinition],
) -> None:
    """Prevent two distinct agents from claiming the same physical desktop EXE unless manually overridden."""
    by_key: dict[str, list[str]] = {}
    for aid, inst in installations.items():
        if not inst.has_desktop or not inst.desktop_exe or inst.manual_override.get('desktop'):
            continue
        key = canonical_path_key(inst.desktop_exe)
        if key:
            by_key.setdefault(key, []).append(aid)

    claimed_keys: set[str] = {
        canonical_path_key(inst.desktop_exe)
        for inst in installations.values()
        if inst.has_desktop and inst.desktop_exe and inst.manual_override.get('desktop')
    }

    for key, aids in by_key.items():
        if len(aids) < 2 and key not in claimed_keys:
            claimed_keys.add(key)
            continue

        def _claim_rank(agent_id: str) -> tuple[int, int, int, str]:
            inst = installations[agent_id]
            top = next((c for c in inst.desktop_candidates if c.canonical_key == key), None)
            if top is None:
                return (0, 0, 0, agent_id)
            return (-top.identity_score, -(top.score + top.identity_score), -(1 if top.confidence == 'high' else 0), agent_id)

        ranked = sorted(aids, key=_claim_rank)
        winner = ranked[0] if key not in claimed_keys else None
        if winner is not None:
            claimed_keys.add(key)
        losers = ranked[1:] if winner is not None else ranked
        for loser_id in losers:
            inst = installations[loser_id]
            alt = next(
                (
                    c for c in inst.desktop_candidates
                    if c.canonical_key and c.canonical_key != key and c.canonical_key not in claimed_keys
                ),
                None,
            )
            if alt is not None:
                claimed_keys.add(alt.canonical_key)
                inst.desktop_exe = '' if alt.path.startswith('msix://') else alt.path
                inst.desktop_source = alt.source
                inst.desktop_version = alt.version
                inst.product_name = alt.product_name or inst.display_name
                inst.package_identity = alt.package_identity
                inst.desktop_status = (
                    ValidationStatus.VERIFIED.value if alt.confidence == 'high'
                    else ValidationStatus.VALID_UNVERIFIED.value
                )
                inst.installation_root = str(Path(alt.path).parent) if (alt.path and not alt.path.startswith('msix://')) else inst.installation_root
                if inst.desktop_resolved is not None:
                    inst.desktop_resolved = ResolvedExecutable(
                        path=alt.path,
                        source=alt.source,
                        version=alt.version,
                        confidence=alt.confidence,
                        validation_status=inst.desktop_status,
                        package_identity=alt.package_identity,
                        is_manual=False,
                        manual_path_invalid=False,
                        installation_root=inst.installation_root,
                        portable=alt.portable,
                    )
            else:
                inst.has_desktop = False
                inst.desktop_exe = ''
                inst.desktop_source = ''
                inst.desktop_version = ''
                inst.package_identity = ''
                inst.running_desktop = False
                inst.desktop_status = ValidationStatus.NOT_FOUND.value
                inst.installed = inst.has_cli
                inst.validation_status = inst.cli_status if inst.has_cli else ValidationStatus.NOT_FOUND.value
                if inst.desktop_resolved is not None:
                    inst.desktop_resolved = ResolvedExecutable()


def _persist_discovery_cache(
    installations: dict[str, AgentInstallation],
    *,
    home: Path,
    base_entries: dict[str, dict[str, Any]] | None = None,
    now_ts: float | None = None,
    expected_config_revision: int | None = None,
    expected_cache_epoch: int | None = None,
    expected_result_revision: int | None = None,
    result_revision: int | None = None,
    staged: bool = False,
    raise_on_error: bool = False,
) -> bool:
    """Atomically persist verified disk paths to discovery_cache.json (or staged file) under cross-process lock.

    Returns True if written, or False if aborted because another process modified config/cache/result.
    """
    ts = now_ts if now_ts is not None else time.time()
    with config_file_lock(home):
        shared = load_shared_state(home)
        if expected_config_revision is not None and shared['configRevision'] != expected_config_revision:
            return False
        if expected_cache_epoch is not None and shared['cacheEpoch'] != expected_cache_epoch:
            return False
        if expected_result_revision is not None and shared['resultRevision'] != expected_result_revision:
            return False
        entries = dict(base_entries) if base_entries is not None else load_discovery_cache(home)
        for aid, inst in installations.items():
            c_rec: dict[str, Any] = {'last_verified': ts, 'product_name': inst.product_name}
            if inst.has_desktop and inst.desktop_exe and Path(inst.desktop_exe).is_file():
                fp = file_fingerprint(inst.desktop_exe)
                c_rec['desktop_exe'] = inst.desktop_exe
                c_rec['desktop_source'] = inst.desktop_source
                c_rec['desktop_version'] = inst.desktop_version
                if fp:
                    c_rec['desktop_mtime_ns'], c_rec['desktop_size'] = fp
            if inst.has_cli and inst.cli_exe and Path(inst.cli_exe).is_file():
                fp = file_fingerprint(inst.cli_exe)
                c_rec['cli_exe'] = inst.cli_exe
                c_rec['cli_source'] = inst.cli_source
                if fp:
                    c_rec['cli_mtime_ns'], c_rec['cli_size'] = fp
            if 'desktop_exe' in c_rec or 'cli_exe' in c_rec:
                entries[aid] = c_rec
            else:
                entries.pop(aid, None)
        save_discovery_cache(
            entries,
            home=home,
            config_revision=shared['configRevision'],
            cache_epoch=shared['cacheEpoch'],
            result_revision=result_revision,
            staged=staged,
            raise_on_error=raise_on_error,
        )
        return True


def _persist_scan_dir_stats(
    dir_reports: list[dict[str, Any]],
    current_cfg: DiscoveryConfig,
    home: Path,
    *,
    expected_config_revision: int | None = None,
    expected_cache_epoch: int | None = None,
    expected_result_revision: int | None = None,
    result_revision: int | None = None,
    staged: bool = False,
    raise_on_error: bool = False,
) -> bool:
    """Persist scan directory statistics under cross-process lock, keeping ONLY active configured dirs."""
    if not dir_reports:
        return True
    with config_file_lock(home):
        shared = load_shared_state(home)
        if expected_config_revision is not None and shared['configRevision'] != expected_config_revision:
            return False
        if expected_cache_epoch is not None and shared['cacheEpoch'] != expected_cache_epoch:
            return False
        if expected_result_revision is not None and shared['resultRevision'] != expected_result_revision:
            return False
        try:
            latest_cfg = load_discovery_config(home, strict=True)
        except ConfigReadError:
            return False
        existing_stats = load_scan_dir_stats(home)
        rep_map = {
            os.path.normcase(os.path.normpath(str(r.get('path') or ''))): r
            for r in dir_reports
            if str(r.get('path') or '').strip()
        }
        active_norms = {
            os.path.normcase(os.path.normpath(sd.path)): sd
            for sd in latest_cfg.scan_dirs
        }
        merged: dict[str, dict[str, Any]] = {}
        for norm, sd in active_norms.items():
            if not sd.enabled:
                merged[norm] = {
                    'path': sd.path,
                    'maxDepth': sd.max_depth,
                    'foundCount': None,
                    'lastScanned': None,
                    'status': 'disabled',
                }
            elif norm in rep_map:
                rep = rep_map[norm]
                fc = rep.get('foundCount')
                ls = rep.get('lastScanned')
                merged[norm] = {
                    'path': sd.path,
                    'maxDepth': sd.max_depth,
                    'foundCount': (int(fc) if fc is not None else None),
                    'lastScanned': (float(ls) if ls is not None else None),
                    'status': str(rep.get('status') or 'ok'),
                }
            elif norm in existing_stats:
                merged[norm] = existing_stats[norm]
        save_scan_dir_stats(
            merged,
            home=home,
            result_revision=result_revision,
            config_revision=shared['configRevision'],
            cache_epoch=shared['cacheEpoch'],
            staged=staged,
            raise_on_error=raise_on_error,
        )
        return True


class AgentDiscoveryService:
    """Thread-safe stateful coordinator for configuration, caching, cancellation, and unified reads."""

    def __init__(self, home: Path | None = None) -> None:
        self._home = home
        self._lock = threading.RLock()
        self._generation = 0
        self._config_revision = 0
        self._cache_epoch = 0
        self._closing = False
        self._cancel_event: threading.Event | None = None
        self._result: DiscoveryResult | None = None
        self._last_scan_result: DiscoveryResult | None = None
        self._scanning = False

    @property
    def home(self) -> Path:
        return self._home or Path.home()

    def _invalidate_inflight_scans(self, *, bump_config: bool = False, bump_cache: bool = False) -> None:
        """Invalidate all currently running scans so stale results can never commit to memory, cache, or stats."""
        self._generation += 1
        if bump_config:
            self._config_revision += 1
            if self._result is not None:
                self._result.stale = True
        if bump_cache:
            self._cache_epoch += 1
            if self._result is not None:
                self._result.stale = True
        if self._cancel_event is not None:
            self._cancel_event.set()

    def close(self) -> None:
        with self._lock:
            self._closing = True
            self._invalidate_inflight_scans()

    def get_config(self, *, strict: bool = False) -> DiscoveryConfig:
        return load_discovery_config(self.home, strict=strict)

    def update_config(
        self,
        *,
        sources: dict[str, bool] | None = None,
        scan_dirs: list[dict[str, Any]] | None = None,
        excluded_dir_names: list[str] | None = None,
    ) -> DiscoveryConfig:
        if sources is not None:
            if not isinstance(sources, dict):
                raise ValueError('sources 必须是对象')
            for k, v in sources.items():
                if not isinstance(k, str) or not isinstance(v, bool):
                    raise ValueError(f'sources.{k} 必须是布尔值')
        if scan_dirs is not None:
            if not isinstance(scan_dirs, list):
                raise ValueError('scanDirs 必须是列表')
            parsed_dirs = [ScanDirConfig.from_dict(item, strict=True, require_complete=False) for item in scan_dirs]
        else:
            parsed_dirs = None
        if excluded_dir_names is not None:
            if not isinstance(excluded_dir_names, list) or any(
                (not isinstance(x, str) or not x.strip()) for x in excluded_dir_names
            ):
                raise ValueError('excludedDirNames 必须是非空字符串列表')
            parsed_excl = [x.strip() for x in excluded_dir_names]
        else:
            parsed_excl = None

        with self._lock, config_file_lock(self.home):
            cfg = self.get_config(strict=True)
            old_norms = {os.path.normcase(os.path.normpath(d.path)) for d in cfg.scan_dirs}
            if sources is not None:
                for k, v in sources.items():
                    if k in cfg.sources:
                        cfg.sources[k] = v
            if parsed_dirs is not None:
                cfg.scan_dirs = parsed_dirs
            if parsed_excl is not None:
                cfg.excluded_dir_names = parsed_excl
            self._invalidate_inflight_scans(bump_config=True)
            saved = save_discovery_config(cfg, self.home)
            if parsed_dirs is not None:
                new_norms = {os.path.normcase(os.path.normpath(d.path)) for d in cfg.scan_dirs}
                removed_norms = old_norms - new_norms
                if removed_norms:
                    stats = load_scan_dir_stats(self.home)
                    changed = False
                    for rn in removed_norms:
                        if rn in stats:
                            stats.pop(rn, None)
                            changed = True
                    if changed:
                        shared = load_shared_state(self.home)
                        stats_rev = int(shared.get('statsResultRevision', 0) or 0)
                        if stats_rev <= 0 and not shared.get('_hasStatsRevField', False):
                            stats_rev = int(shared.get('resultRevision', 0) or 0)
                        rev_arg = stats_rev if stats_rev > 0 else None
                        if rev_arg is not None and scan_stats_rev_path(self.home, rev_arg).is_file():
                            save_scan_dir_stats(stats, self.home, result_revision=rev_arg, staged=True)
                        save_scan_dir_stats(stats, self.home, result_revision=rev_arg)
            return saved

    def add_scan_dir(self, path: str, max_depth: int = 3, enabled: bool = True) -> DiscoveryConfig:
        if not isinstance(path, str) or not path.strip():
            raise ValueError('扫描目录不能为空')
        if not isinstance(enabled, bool):
            raise ValueError('enabled 必须是布尔值')
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not (1 <= max_depth <= 8):
            raise ValueError('maxDepth 必须是 1 到 8 之间的整数')
        cleaned = path.strip()
        with self._lock, config_file_lock(self.home):
            cfg = self.get_config(strict=True)
            norm = os.path.normcase(os.path.normpath(cleaned))
            for item in cfg.scan_dirs:
                if os.path.normcase(os.path.normpath(item.path)) == norm:
                    item.enabled = enabled
                    item.max_depth = max_depth
                    self._invalidate_inflight_scans(bump_config=True)
                    return save_discovery_config(cfg, self.home)
            cfg.scan_dirs.append(ScanDirConfig(path=cleaned, enabled=enabled, max_depth=max_depth))
            self._invalidate_inflight_scans(bump_config=True)
            return save_discovery_config(cfg, self.home)

    def remove_scan_dir(self, path: str) -> DiscoveryConfig:
        norm = os.path.normcase(os.path.normpath(str(path or '').strip()))
        with self._lock, config_file_lock(self.home):
            cfg = self.get_config(strict=True)
            cfg.scan_dirs = [d for d in cfg.scan_dirs if os.path.normcase(os.path.normpath(d.path)) != norm]
            self._invalidate_inflight_scans(bump_config=True)
            saved = save_discovery_config(cfg, self.home)
            # Prune removed dir from scan stats immediately while preserving committed stats revision
            stats = load_scan_dir_stats(self.home)
            if norm in stats:
                stats.pop(norm, None)
                shared = load_shared_state(self.home)
                stats_rev = int(shared.get('statsResultRevision', 0) or 0)
                if stats_rev <= 0 and not shared.get('_hasStatsRevField', False):
                    stats_rev = int(shared.get('resultRevision', 0) or 0)
                rev_arg = stats_rev if stats_rev > 0 else None
                if rev_arg is not None and scan_stats_rev_path(self.home, rev_arg).is_file():
                    save_scan_dir_stats(stats, self.home, result_revision=rev_arg, staged=True)
                save_scan_dir_stats(stats, self.home, result_revision=rev_arg)
            return saved

    def _known_desktop_keys_for_agent(self, aid: str, cfg: DiscoveryConfig) -> set[str]:
        keys: set[str] = set()
        manual_desk = (cfg.manual_desktop_paths or {}).get(aid, '').strip()
        if manual_desk:
            keys.add(canonical_path_key(expand_local_path(manual_desk, self.home)))
        if self._result is not None and aid in self._result.installations:
            inst = self._result.installations[aid]
            if inst.desktop_exe:
                keys.add(canonical_path_key(inst.desktop_exe))
            for c in inst.desktop_candidates:
                if c.canonical_key and not c.canonical_key.startswith('msix:'):
                    keys.add(c.canonical_key)
        return {k for k in keys if k}

    def set_manual_path(
        self,
        agent_id: str,
        channel: str,
        exe_path: str,
        *,
        confirm: bool = False,
        confirmation_fingerprint: str = '',
        pe_reader: Callable[[Path], PEVersionInfo] = read_pe_version_info,
    ) -> DiscoveryConfig:
        aid = str(agent_id or '').strip().lower()
        ch = str(channel or '').strip().lower()
        if not aid or ch not in ('desktop', 'cli'):
            raise ManualPathValidationError('agent_id 或 channel 无效', error_code='MANUAL_PATH_INVALID')
        cleaned = str(exe_path or '').strip()
        conf_key = f'{aid}:{ch}'
        with self._lock, config_file_lock(self.home):
            cfg = self.get_config(strict=True)
            target_map = cfg.manual_desktop_paths if ch == 'desktop' else cfg.manual_cli_paths
            if not cleaned:
                target_map.pop(aid, None)
                cfg.manual_confirmations.pop(conf_key, None)
            else:
                resolved = expand_local_path(cleaned, self.home)
                desktop_keys = self._known_desktop_keys_for_agent(aid, cfg) if ch == 'cli' else None
                manual_cli_keys = {
                    canonical_path_key(expand_local_path(p, self.home))
                    for p in cfg.manual_cli_paths.values()
                    if str(p or '').strip()
                }
                norm_key, cur_fp = compute_manual_identity_fingerprint(aid, ch, resolved)
                expected_fp = str(confirmation_fingerprint or '').strip()
                # First run strict validation without confirmation bypass so explicit rejections
                # (wrong product, wrong channel, missing target, cyclic delegation, invalid PE)
                # are NEVER downgraded to PENDING_CONFIRMATION even when confirm=True.
                strict_outcome = validate_manual_path(
                    aid,
                    ch,
                    resolved,
                    desktop_paths=desktop_keys,
                    pe_reader=pe_reader,
                    allow_confirmed=False,
                    manual_cli_keys=manual_cli_keys,
                )
                if strict_outcome.ok:
                    outcome = strict_outcome
                elif not strict_outcome.requires_confirmation:
                    raise ManualPathValidationError(
                        strict_outcome.error_message or f'手动路径验证失败：{resolved}',
                        error_code=strict_outcome.error_code or 'MANUAL_PATH_INVALID',
                        validation_status=strict_outcome.validation_status,
                        requires_confirmation=False,
                        expected_product=strict_outcome.expected_product,
                        detected_product=strict_outcome.detected_product,
                        confirmation_fingerprint='',
                    )
                else:
                    # Target requires explicit confirmation bound to the exact fingerprint shown to the user.
                    if not confirm:
                        raise ManualPathValidationError(
                            strict_outcome.error_message or f'请确认保存该路径：{resolved}',
                            error_code=strict_outcome.error_code or 'PENDING_CONFIRMATION',
                            validation_status=strict_outcome.validation_status or 'pending_confirmation',
                            requires_confirmation=True,
                            expected_product=strict_outcome.expected_product,
                            detected_product=strict_outcome.detected_product,
                            confirmation_fingerprint=cur_fp,
                        )
                    if not expected_fp:
                        raise ManualPathValidationError(
                            f'缺少确认指纹，请先核对目标后重新确认：{resolved}',
                            error_code='PENDING_CONFIRMATION',
                            validation_status='pending_confirmation',
                            requires_confirmation=True,
                            expected_product=strict_outcome.expected_product,
                            detected_product=strict_outcome.detected_product,
                            confirmation_fingerprint=cur_fp,
                        )
                    if expected_fp != cur_fp:
                        raise ManualPathValidationError(
                            f'确认期间目标文件已发生变化，请重新核对并确认：{resolved}',
                            error_code='PENDING_CONFIRMATION',
                            validation_status='pending_confirmation',
                            requires_confirmation=True,
                            expected_product=strict_outcome.expected_product,
                            detected_product=strict_outcome.detected_product,
                            confirmation_fingerprint=cur_fp,
                        )
                    outcome = validate_manual_path(
                        aid,
                        ch,
                        resolved,
                        desktop_paths=desktop_keys,
                        pe_reader=pe_reader,
                        allow_confirmed=True,
                        manual_cli_keys=manual_cli_keys,
                    )
                    if not outcome.ok:
                        raise ManualPathValidationError(
                            outcome.error_message or f'手动路径验证失败：{resolved}',
                            error_code=outcome.error_code or 'MANUAL_PATH_INVALID',
                            validation_status=outcome.validation_status,
                            requires_confirmation=outcome.requires_confirmation,
                            expected_product=outcome.expected_product,
                            detected_product=outcome.detected_product,
                            confirmation_fingerprint=cur_fp if outcome.requires_confirmation else '',
                        )
                target_map[aid] = str(resolved)
                if confirm and not outcome.verified:
                    cfg.manual_confirmations[conf_key] = {
                        'normalizedPath': norm_key,
                        'fingerprint': cur_fp,
                        'confirmedAt': time.time(),
                    }
                else:
                    cfg.manual_confirmations.pop(conf_key, None)
            self._invalidate_inflight_scans(bump_config=True)
            return save_discovery_config(cfg, self.home)

    def set_preferred_instance(self, agent_id: str, channel: str, exe_path: str) -> DiscoveryConfig:
        aid = str(agent_id or '').strip().lower()
        ch = str(channel or '').strip().lower()
        if not aid or ch not in ('desktop', 'cli'):
            raise ValueError('agent_id 或 channel 无效')
        with self._lock, config_file_lock(self.home):
            cfg = self.get_config(strict=True)
            cleaned = str(exe_path or '').strip()
            if not cleaned:
                if aid in cfg.preferred_instances:
                    cfg.preferred_instances[aid].pop(ch, None)
            else:
                cfg.preferred_instances.setdefault(aid, {})[ch] = cleaned
            self._invalidate_inflight_scans(bump_config=True)
            return save_discovery_config(cfg, self.home)

    def clear_cache(self) -> bool:
        with self._lock, config_file_lock(self.home):
            self._invalidate_inflight_scans(bump_cache=True)
            cleared = clear_discovery_cache(self.home)
            self._result = None
            return cleared

    def cancel_scan(self) -> None:
        with self._lock:
            self._invalidate_inflight_scans()

    def scan(self, *, use_cache: bool = True, agent_id: str | None = None) -> DiscoveryResult:
        catalog = build_agent_catalog()
        gen = 0
        # RC6-01 Window 1: Atomically snapshot config AND shared versions under unified lock order
        # (always self._lock -> config_file_lock) so old config can NEVER be stamped with a newer rev.
        try:
            with self._lock, config_file_lock(self.home):
                self._generation += 1
                gen = self._generation
                cfg_rev = self._config_revision
                cache_ep = self._cache_epoch
                if self._cancel_event is not None:
                    self._cancel_event.set()
                cancel_ev = threading.Event()
                self._cancel_event = cancel_ev
                self._scanning = True
                try:
                    cfg = self.get_config(strict=True)
                except TypeError:
                    cfg = self.get_config()
                start_shared = load_shared_state(self.home)
                disk_rev = max(int(getattr(cfg, 'config_revision', 0)), start_shared['configRevision'])
                disk_cache_epoch = start_shared['cacheEpoch']
                disk_result_rev = start_shared['resultRevision']
                # Never merge a single-agent scan into a missing, incomplete, or stale global snapshot
                snapshot_valid_for_merge = (
                    self._result is not None
                    and len(self._result.installations) >= len(catalog)
                    and int(getattr(self._result, 'config_revision', -1)) == disk_rev
                    and int(getattr(self._result, 'cache_epoch', -1)) == disk_cache_epoch
                    and int(getattr(self._result, 'result_revision', -1)) == disk_result_rev
                    and not bool(getattr(self._result, 'stale', False))
                )
                effective_target = agent_id if (agent_id and snapshot_valid_for_merge) else None
        except ConfigReadError as exc:
            failed = DiscoveryResult(
                installations={},
                stats=_compute_stats({}, supported_count=len(catalog)),
                scanned_at=time.time(),
                duration_ms=0.0,
                generation=gen,
                committed=False,
                stale=True,
                error_code=exc.error_code or 'CONFIG_READ_ERROR',
            )
            with self._lock:
                self._scanning = False
                if self._result is not None:
                    self._result.stale = True
                self._last_scan_result = failed
            return failed
        except TimeoutError:
            failed = DiscoveryResult(
                installations={},
                stats=_compute_stats({}, supported_count=len(catalog)),
                scanned_at=time.time(),
                duration_ms=0.0,
                generation=gen,
                committed=False,
                stale=True,
                error_code='LOCK_TIMEOUT',
            )
            with self._lock:
                self._scanning = False
                self._last_scan_result = failed
            return failed

        try:
            # Compute purely in memory outside cross-process file lock (save_cache=False).
            res = discover_all(
                home=self.home,
                config=cfg,
                use_cache=use_cache,
                save_cache=False,
                cancel_event=cancel_ev,
                target_agent_id=effective_target,
                generation=gen,
            )
            # RC6-01 / RC6-04 Window 2: Single unified commit critical section (self._lock -> config_file_lock)
            # covering version re-check (ALL modes), cache write, stats write, shared state commit, and memory publish.
            try:
                with self._lock, config_file_lock(self.home):
                    try:
                        latest_cfg = self.get_config(strict=True)
                    except TypeError:
                        latest_cfg = self.get_config()
                    latest_shared = load_shared_state(self.home)
                    latest_disk_rev = max(int(getattr(latest_cfg, 'config_revision', 0)), latest_shared['configRevision'])
                    latest_cache_epoch = latest_shared['cacheEpoch']
                    latest_result_rev = latest_shared['resultRevision']
                    # RC6-01: Check shared resultRevision for ALL scan modes (full, regular-partial, partialEscalation)
                    is_valid_commit = (
                        gen == self._generation
                        and cfg_rev == self._config_revision
                        and cache_ep == self._cache_epoch
                        and latest_disk_rev == disk_rev
                        and latest_cache_epoch == disk_cache_epoch
                        and latest_result_rev == disk_result_rev
                        and not cancel_ev.is_set()
                        and not self._closing
                    )
                    if is_valid_commit and effective_target is not None:
                        is_valid_commit = (
                            self._result is not None
                            and len(self._result.installations) >= len(catalog)
                            and int(getattr(self._result, 'config_revision', -1)) == latest_disk_rev
                            and int(getattr(self._result, 'cache_epoch', -1)) == latest_cache_epoch
                            and int(getattr(self._result, 'result_revision', -1)) == latest_result_rev
                            and not bool(getattr(self._result, 'stale', False))
                        )
                    if is_valid_commit:
                        if effective_target is not None and self._result is not None:
                            merged_inst = dict(self._result.installations)
                            merged_inst.update(res.installations)
                            _resolve_cross_agent_desktop_conflicts(merged_inst, {d.agent_id: d for d in catalog})
                            # Single-agent refresh only scanned one agent: preserve prior full-scan directory stats
                            final_res = DiscoveryResult(
                                installations=merged_inst,
                                stats=_compute_stats(merged_inst, supported_count=len(catalog)),
                                scanned_at=res.scanned_at,
                                duration_ms=res.duration_ms,
                                path_drift_warning=res.path_drift_warning,
                                scan_dir_results=list(self._result.scan_dir_results),
                                cache_hits=res.cache_hits,
                                generation=gen,
                                config_revision=latest_disk_rev,
                                cache_epoch=latest_cache_epoch,
                                committed=True,
                                stale=False,
                                error_code='',
                            )
                        else:
                            final_res = res
                            final_res.config_revision = latest_disk_rev
                            final_res.cache_epoch = latest_cache_epoch
                            final_res.committed = True
                            final_res.stale = False
                            final_res.error_code = ''

                        # Two-phase staged commit: stage cache & stats under next_result_rev first,
                        # then atomically publish discovery_state.json as the single commit marker,
                        # then promote staged files. Any failure discards staged files so uncommitted
                        # cache/stats are never visible to other readers or processes.
                        next_result_rev = int(latest_result_rev) + 1
                        persist_error = ''
                        committed = False
                        staged_stats_written = False
                        try:
                            committed = _persist_discovery_cache(
                                final_res.installations,
                                home=self.home,
                                now_ts=final_res.scanned_at,
                                expected_config_revision=disk_rev,
                                expected_cache_epoch=disk_cache_epoch,
                                expected_result_revision=disk_result_rev,
                                result_revision=next_result_rev,
                                staged=True,
                                raise_on_error=True,
                            )
                        except OSError:
                            persist_error = 'CACHE_PERSIST_FAILED'
                            committed = False
                        should_persist_stats = (effective_target is None and bool(final_res.scan_dir_results))
                        if committed and should_persist_stats:
                            try:
                                stats_ok = _persist_scan_dir_stats(
                                    final_res.scan_dir_results,
                                    latest_cfg,
                                    self.home,
                                    expected_config_revision=disk_rev,
                                    expected_cache_epoch=disk_cache_epoch,
                                    expected_result_revision=disk_result_rev,
                                    result_revision=next_result_rev,
                                    staged=True,
                                    raise_on_error=True,
                                )
                                if not stats_ok:
                                    committed = False
                                else:
                                    staged_stats_written = True
                            except OSError:
                                persist_error = 'STATS_PERSIST_FAILED'
                                committed = False
                        if committed:
                            try:
                                new_state = update_shared_state(
                                    self.home,
                                    bump_result_revision=True,
                                    stats_result_revision=(next_result_rev if staged_stats_written else None),
                                )
                            except OSError:
                                persist_error = 'STATE_PERSIST_FAILED'
                                committed = False
                            else:
                                promote_staged_discovery_cache(self.home, result_revision=next_result_rev)
                                if staged_stats_written:
                                    promote_staged_scan_dir_stats(self.home, result_revision=next_result_rev)
                                final_res.result_revision = new_state['resultRevision']
                                self._result = final_res
                                self._last_scan_result = final_res
                                return final_res
                        discard_staged_discovery_cache(self.home, result_revision=next_result_rev)
                        discard_staged_scan_dir_stats(self.home, result_revision=next_result_rev)
                        if persist_error:
                            res.config_revision = disk_rev
                            res.cache_epoch = disk_cache_epoch
                            res.result_revision = latest_result_rev
                            res.committed = False
                            res.stale = True
                            res.error_code = persist_error
                            if self._result is not None:
                                self._result.stale = True
                            self._last_scan_result = res
                            return res

                    # Scan was superseded, cancelled, or invalidated by a concurrent local/cross-process change
                    res.config_revision = disk_rev
                    res.cache_epoch = disk_cache_epoch
                    res.result_revision = disk_result_rev
                    res.committed = False
                    res.stale = True
                    res.error_code = 'SCAN_SUPERSEDED'
                    if self._result is not None:
                        if (
                            int(getattr(self._result, 'config_revision', -1)) != latest_disk_rev
                            or int(getattr(self._result, 'cache_epoch', -1)) != latest_cache_epoch
                            or int(getattr(self._result, 'result_revision', -1)) != latest_result_rev
                        ):
                            self._result.stale = True
                    self._last_scan_result = res
                    return res
            except ConfigReadError as exc:
                res.config_revision = disk_rev
                res.cache_epoch = disk_cache_epoch
                res.result_revision = disk_result_rev
                res.committed = False
                res.stale = True
                res.error_code = exc.error_code or 'CONFIG_READ_ERROR'
                with self._lock:
                    if self._result is not None:
                        self._result.stale = True
                    self._last_scan_result = res
                return res
            except TimeoutError:
                res.config_revision = disk_rev
                res.cache_epoch = disk_cache_epoch
                res.result_revision = disk_result_rev
                res.committed = False
                res.stale = True
                res.error_code = 'LOCK_TIMEOUT'
                with self._lock:
                    if self._result is not None:
                        self._result.stale = True
                    self._last_scan_result = res
                return res
        finally:
            with self._lock:
                if gen == self._generation:
                    self._scanning = False

    def get_result(self, *, auto_scan: bool = True) -> DiscoveryResult:
        with self._lock:
            if self._result is not None:
                return self._result
        if auto_scan:
            return self.scan(use_cache=True)
        return DiscoveryResult(installations={}, stats=_compute_stats({}, len(build_agent_catalog())), scanned_at=0.0, duration_ms=0.0)

    def get_installation(self, agent_id: str) -> AgentInstallation | None:
        res = self.get_result(auto_scan=False)
        return res.installations.get(agent_id)

    def diagnostics_report(self, *, include_raw_paths: bool = False) -> dict[str, Any]:
        res = self.get_result(auto_scan=True)
        return build_diagnostics_report(res, self.get_config(), include_raw_paths=include_raw_paths, home=self.home)


_GLOBAL_SERVICE = AgentDiscoveryService()


def get_service() -> AgentDiscoveryService:
    return _GLOBAL_SERVICE
