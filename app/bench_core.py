"""Local CLI bench execution, upstream usage collection and durable run records."""
from __future__ import annotations

import collections
import copy
import contextlib
import csv
import dataclasses
import hashlib
import http.client
import json
import os
import pathlib
import queue
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from observations import ObservationCollector
import runtime_monitor as RM
try:
    import agent_registry as _AR
except Exception:
    _AR = None

APP_HOME = pathlib.Path(os.environ.get('AGENT_BENCH_HOME')
                        or pathlib.Path(__file__).resolve().parent).resolve()
USER_HOME = pathlib.Path.home()
MODEL = os.environ.get('AGENT_BENCH_MODEL') or 'deepseek-v4.1-flash'
UPSTREAM = 'https://opencode.ai/zen/go/v1/chat/completions'
AGENTS = {
    'codex': 'Codex',
    'claude': 'Claude',
    'antigravity': 'Antigravity',
    'qoder': 'Qoder',
    'codebuddy': 'CodeBuddy',
    'workbuddy': 'WorkBuddy',
    'workbuddy-ai': 'WorkBuddy AI',
    'pi': 'Pi',
    'opencode': 'OpenCode',
    'dsh': 'DeepSeek Harness',
    'zcode': 'ZCode',
    'trae-cn': 'Trae CN',
    'ollama': 'Ollama',
}
AGENT_KINDS = {
    'codex': 'Desktop + CLI',
    'claude': 'Desktop + CLI',
    'antigravity': 'Desktop + Agent',
    'qoder': 'Desktop + CLI',
    'codebuddy': 'CLI',
    'workbuddy': 'Desktop',
    'workbuddy-ai': 'Desktop',
    'pi': 'Desktop + CLI',
    'opencode': 'Desktop + CLI',
    'dsh': 'Desktop + CLI',
    'zcode': 'Desktop + CLI',
    'trae-cn': 'Desktop + CLI',
    'ollama': 'Desktop + CLI',
}
_RELAY_AGENTS = frozenset(('claude', 'codebuddy', 'qoder', 'pi'))


def _generic_agent_spec(agent):
    if not agent or agent in AGENTS or _AR is None:
        return None
    return _AR.get_spec(agent)


def all_agents():
    merged = dict(AGENTS)
    if _AR is not None:
        for key, spec in _AR.get_discovered().items():
            if key not in merged:
                merged[key] = spec.label
    return merged


def is_known_agent(agent):
    return bool(agent and (agent in AGENTS or _generic_agent_spec(agent) is not None))


def agent_label(agent):
    if agent in AGENTS:
        return AGENTS[agent]
    spec = _generic_agent_spec(agent)
    return spec.label if spec is not None else str(agent)


def agent_kind(agent):
    if agent in AGENT_KINDS:
        return AGENT_KINDS[agent]
    spec = _generic_agent_spec(agent)
    return spec.kind if spec is not None else 'CLI'
_PROGRAMS = pathlib.Path(os.getenv('LOCALAPPDATA') or USER_HOME / 'AppData/Local') / 'Programs'
def _installed(key, rel, display_names=()):
    override = os.getenv('AGENT_BENCH_' + key + '_EXE')
    if override:
        return pathlib.Path(override)
    for folder in (_PROGRAMS, pathlib.Path(os.getenv('ProgramFiles') or _PROGRAMS)):
        if (folder / rel).is_file():
            return folder / rel
    exe_name = pathlib.Path(rel).name
    which_hit = shutil.which(exe_name)
    if which_hit:
        return pathlib.Path(which_hit)
    if _AR is not None and display_names:
        found = _AR.find_installed_exe(display_names=tuple(display_names), exe_names=(exe_name,))
        if found is not None:
            return found
    return _PROGRAMS / rel

PI_ROOT = pathlib.Path(os.getenv('AGENT_BENCH_PI_ROOT') or _PROGRAMS / 'PiAgentDesktop')
QODER_EXE = _installed('QODER', 'Qoder/Qoder.exe', ('Qoder',))
WORKBUDDY_EXE = _installed('WORKBUDDY', 'WorkBuddy/WorkBuddy.exe', ('WorkBuddy',))
WORKBUDDY_AI_EXE = _installed('WORKBUDDY_AI', 'WorkBuddyAI/WorkBuddyAI.exe', ('WorkBuddy AI', 'WorkBuddyAI'))
ZCODE_EXE = _installed('ZCODE', 'ZCode/ZCode.exe', ('ZCode',))
DSH_EXE = _installed('DSH', 'DeepseekHarness/DSH Tauri/deepseek-harness-desktop.exe', ('DSH Tauri', 'Deepseek Harness Desktop'))
CLAUDE_UPSTREAM = 'https://opencode.ai/inference/go/anthropic/v1/messages'
SKILLS = ('mainland-mirror-download', 'tool-recovery-first')
TZ = timezone(timedelta(hours=8))
CREATE_FLAGS = (getattr(subprocess, 'CREATE_NO_WINDOW', 0) |
                getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
from execution_policy import apply_execution_policy


def normalize_timeout(value, default=None):
    """0 / blank / None / '不限时' mean unlimited (None).  Positive values stay
    positive and are never silently rewritten; negative values are rejected."""
    if value is None:
        return default
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ('', '0', 'none', 'null', 'unlimited', 'inf', '不限时', '无限制', '不限制'):
            return default
        value = text
    if isinstance(value, bool):
        raise ValueError('时限必须为数字或留空（不限时）。')
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise ValueError('时限必须为数字或留空（不限时）。') from None
    if seconds < 0:
        raise ValueError('时限不能为负数；留空或 0 表示不限时。')
    if seconds == 0:
        return default
    return int(seconds)


def now():
    return datetime.now(TZ).isoformat(timespec='seconds')


def read_json(path, default=None):
    try:
        return json.loads(pathlib.Path(path).read_text('utf-8-sig'))
    except (OSError, ValueError):
        return copy.deepcopy(default)


def write_json(path, data):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', 'utf-8')
    temp.replace(path)


def redact(text, secrets=()):
    for secret in secrets:
        if secret:
            text = text.replace(secret, '[REDACTED]')
    return re.sub(r'oc_sk_[A-Za-z0-9_-]+', '[REDACTED]', text)


def credential():
    value = os.environ.get('OPENCODE_GO_API_KEY')
    if not value and os.name == 'nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
                value = winreg.QueryValueEx(key, 'OPENCODE_GO_API_KEY')[0]
        except OSError:
            pass
    if not value:
        models = read_json(USER_HOME / '.codebuddy/models.json', {})
        for model in models.get('models', []) if isinstance(models, dict) else models:
            if model.get('id') == MODEL:
                value = model.get('apiKey')
    if not value or '${' in value:
        raise RuntimeError('未找到 OpenCode Go 密钥。请检查现有 CLI 配置或用户环境变量 OPENCODE_GO_API_KEY。')
    return value


def pi_program():
    """Locate Pi across the flat (<=1.2), nested (>=1.5), and custom install layouts."""
    candidates = [PI_ROOT / 'Pi Agent Desktop' / 'Pi Agent Desktop.exe',
                  PI_ROOT / 'Pi Agent Desktop.exe']
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    for candidate in PI_ROOT.glob('*/Pi Agent Desktop.exe'):
        if candidate.is_file():
            return candidate
    if _AR is not None:
        found = _AR.find_installed_exe(display_names=('Pi Agent Desktop',), exe_names=('Pi Agent Desktop.exe',))
        if found is not None:
            return found
    return candidates[0]


def pi_cli_bundle(program):
    return (program.parent / 'resources/app.asar/node_modules'
            / '@earendil-works/pi-coding-agent/dist/bundle/cli.js')


def _first_existing(candidates, fallback):
    for item in candidates:
        if not item:
            continue
        p = pathlib.Path(item)
        if p.is_file():
            return p
    return pathlib.Path(fallback)


@dataclasses.dataclass(frozen=True)
class ResolvedInvocation:
    agent_id: str
    channel: str
    executable: str = ''
    argv_prefix: tuple[str, ...] = ()
    target: str = ''
    working_directory: str = ''
    required_runtime: str = ''
    runtime_available: bool = True
    source: str = ''
    validation_status: str = 'not_found'
    manual_override: bool = False
    selected_instance: str = ''
    config_revision: int = 0
    discovery_generation: int = 0
    failure_code: str = ''
    failure_message: str = ''


def resolve_agent_installation(agent_id: str):
    return _unified_installation(agent_id)


def _current_discovery_context(agent_id: str):
    """Return (inst, cfg, unified_res, home, cfg_error) for live invocation verification."""
    inst = _unified_installation(agent_id)
    unified_res = None
    cfg = None
    cfg_error = ''
    home = USER_HOME
    if _AR is not None:
        try:
            unified_res = _AR.get_unified_result(auto_scan=False)
        except Exception:
            unified_res = None
        try:
            svc = _AR.get_discovery_service()
            if svc is not None:
                home = getattr(svc, 'home', USER_HOME) or USER_HOME
                from agent_discovery.models import load_discovery_config
                cfg = load_discovery_config(home, strict=True)
        except Exception as exc:
            cfg = None
            err_code = str(getattr(exc, 'error_code', '') or 'CONFIG_READ_ERROR')
            cfg_error = f'{err_code}:{exc}'
    return inst, cfg, unified_res, home, cfg_error


def _build_cli_argv_prefix(cli_p: pathlib.Path) -> tuple[str, tuple[str, ...], str, bool]:
    ext = cli_p.suffix.lower()
    if ext in ('.js', '.cjs', '.mjs'):
        node = shutil.which('node') or shutil.which('node.exe') or ''
        if not node:
            return '', (), 'Node.js', False
        return node, (node, str(cli_p)), 'Node.js', True
    if ext == '.py':
        py = shutil.which('python') or shutil.which('python3') or sys.executable
        if not py:
            return '', (), 'Python', False
        return py, (py, str(cli_p)), 'Python', True
    if ext == '.ps1':
        pwsh = shutil.which('pwsh') or shutil.which('powershell') or shutil.which('powershell.exe') or ''
        if not pwsh:
            return '', (), 'PowerShell', False
        return pwsh, (pwsh, '-NoProfile', '-File', str(cli_p)), 'PowerShell', True
    if ext == '':
        try:
            head = cli_p.read_bytes()[:256]
        except OSError:
            head = b''
        if head.startswith(b'#!'):
            line = head.splitlines()[0].decode('utf-8', errors='ignore').lower()
            if 'node' in line:
                node = shutil.which('node') or shutil.which('node.exe') or ''
                if not node:
                    return '', (), 'Node.js', False
                return node, (node, str(cli_p)), 'Node.js', True
            if 'bun' in line:
                bun = shutil.which('bun') or shutil.which('bun.exe') or ''
                if not bun:
                    return '', (), 'Bun', False
                return bun, (bun, str(cli_p)), 'Bun', True
            if 'python' in line:
                py = shutil.which('python') or shutil.which('python3') or sys.executable
                if not py:
                    return '', (), 'Python', False
                return py, (py, str(cli_p)), 'Python', True
    return str(cli_p), (str(cli_p),), '', True


def _map_outcome_failure_code(outcome, *, is_manual: bool) -> str:
    code = getattr(outcome, 'error_code', '') or ''
    if code in ('CLI_SHIM_TARGET_MISSING', 'CLI_RUNTIME_MISSING', 'PENDING_CONFIRMATION'):
        return code
    st = getattr(outcome, 'validation_status', '') or ''
    if st == 'pending_confirmation':
        return 'PENDING_CONFIRMATION'
    if is_manual:
        if code == 'MANUAL_PATH_NOT_FOUND':
            return 'MANUAL_PATH_NOT_FOUND'
        if st == 'identity_mismatch':
            return 'MANUAL_IDENTITY_MISMATCH'
        if st == 'channel_mismatch':
            return 'MANUAL_CHANNEL_MISMATCH'
        return 'MANUAL_PATH_INVALID'
    return 'SELECTED_INSTANCE_INVALID'


def resolve_agent_invocation(
    agent_id: str,
    channel: str = 'cli',
    purpose: str = 'run',
    require_current_validation: bool = True,
) -> ResolvedInvocation:
    """Authoritative invocation resolver with live re-validation, strict manual lock, and zero silent fallback."""
    _ = purpose
    aid = str(agent_id or '').strip().lower()
    ch = str(channel or 'cli').strip().lower()
    inst, cfg, unified_res, home, cfg_error = _current_discovery_context(aid)
    if cfg_error:
        err_code, _, err_msg = cfg_error.partition(':')
        err_code = err_code.strip() or 'CONFIG_READ_ERROR'
        return ResolvedInvocation(
            agent_id=aid,
            channel=ch,
            validation_status='error',
            failure_code=err_code,
            failure_message=f'无法读取发现配置文件，已拒绝继续选路：{err_msg or cfg_error}',
        )
    cfg_rev = int(getattr(cfg, 'config_revision', 0)) if cfg is not None else 0
    disc_gen = int(getattr(unified_res, 'generation', 0)) if unified_res is not None else 0

    snap_manual_override = bool(getattr(inst, 'manual_override', {}).get(ch)) if inst is not None else False
    snap_manual_invalid = bool(getattr(inst, 'manual_invalid', {}).get(ch)) if inst is not None else False
    if cfg is not None:
        # RC6-02: Latest disk config is strictly authoritative; NEVER resurrect a revoked manual path from stale snapshot!
        manual_map = (
            (getattr(cfg, 'manual_desktop_paths', None) or {})
            if ch == 'desktop'
            else (getattr(cfg, 'manual_cli_paths', None) or {})
        )
        manual_raw = str(manual_map.get(aid) or '').strip()
        effective_manual_raw = manual_raw
        is_manual_locked = bool(manual_raw)
    else:
        snap_manual_path = ''
        if inst is not None and (snap_manual_override or snap_manual_invalid):
            snap_manual_path = str(getattr(inst, 'desktop_exe' if ch == 'desktop' else 'cli_exe', '') or '').strip()
        effective_manual_raw = snap_manual_path
        is_manual_locked = bool(snap_manual_override or snap_manual_invalid)

    from agent_discovery.validation import (
        canonical_path_key,
        expand_local_path,
        manual_confirmation_matches,
        validate_manual_path,
    )

    desktop_keys: set[str] = set()
    if ch == 'cli':
        if cfg is not None and (cfg.manual_desktop_paths or {}).get(aid):
            desktop_keys.add(canonical_path_key(expand_local_path(cfg.manual_desktop_paths[aid], home)))
        if inst is not None and getattr(inst, 'desktop_exe', ''):
            desktop_keys.add(canonical_path_key(inst.desktop_exe))
        desktop_keys = {k for k in desktop_keys if k}

    # 1. USER LOCK MODE: Manual override ALWAYS takes absolute precedence; NEVER silently fall back!
    if is_manual_locked:
        if not effective_manual_raw:
            return ResolvedInvocation(
                agent_id=aid,
                channel=ch,
                source='manual',
                validation_status='path_invalid',
                manual_override=True,
                config_revision=cfg_rev,
                discovery_generation=disc_gen,
                failure_code='MANUAL_PATH_NOT_FOUND',
                failure_message=f'{aid} 的手动 {ch.upper()} 路径已失效，未切换到其他程序，请重新指定路径或恢复自动发现。',
            )
        mp = expand_local_path(effective_manual_raw, home)
        if not mp.exists():
            return ResolvedInvocation(
                agent_id=aid,
                channel=ch,
                target=str(mp),
                source='manual',
                validation_status='path_invalid',
                manual_override=True,
                selected_instance=str(mp),
                config_revision=cfg_rev,
                discovery_generation=disc_gen,
                failure_code='MANUAL_PATH_NOT_FOUND',
                failure_message=f'{aid} 的手动 {ch.upper()} 路径已失效或已被移动（{mp}），未切换到其他程序。请重新指定路径或恢复自动发现。',
            )
        resolved_status = 'verified'
        if require_current_validation:
            # RC6-03: Only honor confirmation when the current target identity matches the recorded confirmation!
            confirmed_ok = manual_confirmation_matches(cfg, aid, ch, mp)
            outcome = validate_manual_path(
                aid,
                ch,
                mp,
                desktop_paths=desktop_keys if ch == 'cli' else None,
                allow_confirmed=confirmed_ok,
            )
            if not outcome.ok:
                fcode = _map_outcome_failure_code(outcome, is_manual=True)
                return ResolvedInvocation(
                    agent_id=aid,
                    channel=ch,
                    target=str(mp),
                    source='manual',
                    validation_status=outcome.validation_status,
                    manual_override=True,
                    selected_instance=str(mp),
                    config_revision=cfg_rev,
                    discovery_generation=disc_gen,
                    failure_code=fcode,
                    failure_message=outcome.error_message or f'{aid} 的手动 {ch.upper()} 路径校验未通过，未切换到其他程序。',
                )
            resolved_status = outcome.validation_status or 'verified'
            if ch == 'cli' and not outcome.runtime_available:
                return ResolvedInvocation(
                    agent_id=aid,
                    channel='cli',
                    target=str(mp),
                    working_directory=str(mp.parent),
                    required_runtime=outcome.runtime_required,
                    runtime_available=False,
                    source='manual',
                    validation_status='missing_runtime',
                    manual_override=True,
                    selected_instance=str(mp),
                    config_revision=cfg_rev,
                    discovery_generation=disc_gen,
                    failure_code='CLI_RUNTIME_MISSING',
                    failure_message=f'{aid} 的手动 CLI 缺少所需运行时（{outcome.runtime_required}），未切换到其他程序。',
                )
        if ch == 'cli':
            exe, prefix, req_rt, rt_ok = _build_cli_argv_prefix(mp)
            if not rt_ok:
                return ResolvedInvocation(
                    agent_id=aid,
                    channel='cli',
                    target=str(mp),
                    working_directory=str(mp.parent),
                    required_runtime=req_rt,
                    runtime_available=False,
                    source='manual',
                    validation_status='missing_runtime',
                    manual_override=True,
                    selected_instance=str(mp),
                    config_revision=cfg_rev,
                    discovery_generation=disc_gen,
                    failure_code='CLI_RUNTIME_MISSING',
                    failure_message=f'{aid} 的手动 CLI 缺少所需运行时（{req_rt}），未切换到其他程序。',
                )
            return ResolvedInvocation(
                agent_id=aid,
                channel='cli',
                executable=exe,
                argv_prefix=prefix,
                target=str(mp),
                working_directory=str(mp.parent),
                required_runtime=req_rt,
                runtime_available=True,
                source='manual',
                validation_status=resolved_status,
                manual_override=True,
                selected_instance=str(mp),
                config_revision=cfg_rev,
                discovery_generation=disc_gen,
            )
        return ResolvedInvocation(
            agent_id=aid,
            channel='desktop',
            executable=str(mp),
            argv_prefix=(str(mp),),
            target=str(mp),
            working_directory=str(mp.parent),
            source='manual',
            validation_status=resolved_status,
            manual_override=True,
            selected_instance=str(mp),
            config_revision=cfg_rev,
            discovery_generation=disc_gen,
        )

    # 2. AUTHORITATIVE DISCOVERY SNAPSHOT: never bypass disabled discovery sources or reuse a revoked manual entry!
    if inst is not None:
        ch_src_orig = str(getattr(inst, 'desktop_source' if ch == 'desktop' else 'cli_source', '') or '').strip()
        if cfg is not None and (ch_src_orig == 'manual' or snap_manual_override or snap_manual_invalid):
            # Snapshot entry came from a manual path that has since been revoked in latest config.
            all_disabled = bool(cfg.sources and not any(cfg.sources.values()) and not cfg.scan_dirs)
            if all_disabled:
                return ResolvedInvocation(
                    agent_id=aid,
                    channel=ch,
                    source='',
                    validation_status='not_found',
                    manual_override=False,
                    config_revision=cfg_rev,
                    discovery_generation=disc_gen,
                    failure_code='DISCOVERY_SOURCE_DISABLED',
                    failure_message=f'{aid} 的手动 {ch.upper()} 路径已撤销，且所有自动发现来源已关闭。',
                )
            # Re-discover this single agent under latest config (read-only, save_cache=False) so only fresh non-manual discovery applies.
            try:
                from agent_discovery.resolver import discover_all
                fresh_res = discover_all(home=home, config=cfg, use_cache=True, save_cache=False, target_agent_id=aid)
                inst = fresh_res.installations.get(aid)
            except Exception:
                inst = None
        if inst is None:
            return ResolvedInvocation(
                agent_id=aid,
                channel=ch,
                source='',
                validation_status='not_found',
                manual_override=False,
                config_revision=cfg_rev,
                discovery_generation=disc_gen,
                failure_code='CLI_NOT_DISCOVERED',
                failure_message=f'{aid} 未发现可用 {ch.upper()}。',
            )
        has_ch = bool(getattr(inst, 'has_desktop' if ch == 'desktop' else 'has_cli', False))
        ch_exe = str(getattr(inst, 'desktop_exe' if ch == 'desktop' else 'cli_exe', '') or '').strip()
        ch_src = str(getattr(inst, 'desktop_source' if ch == 'desktop' else 'cli_source', '') or '').strip()
        ch_status = str(getattr(inst, 'desktop_status' if ch == 'desktop' else 'cli_status', 'not_found') or 'not_found')
        if not has_ch or not ch_exe:
            all_disabled = bool(cfg is not None and cfg.sources and not any(cfg.sources.values()) and not cfg.scan_dirs)
            fcode = 'DISCOVERY_SOURCE_DISABLED' if all_disabled else 'CLI_NOT_DISCOVERED'
            fmsg = (
                f'{aid} 未发现可用 {ch.upper()}（所有自动发现来源已关闭且无手动路径）。'
                if all_disabled
                else f'{aid} 未发现可用 {ch.upper()}。'
            )
            return ResolvedInvocation(
                agent_id=aid,
                channel=ch,
                source=ch_src,
                validation_status=ch_status,
                config_revision=cfg_rev,
                discovery_generation=disc_gen,
                failure_code=fcode,
                failure_message=fmsg,
            )
        target_p = pathlib.Path(ch_exe)
        if not target_p.is_file():
            return ResolvedInvocation(
                agent_id=aid,
                channel=ch,
                target=str(target_p),
                source=ch_src,
                validation_status='path_invalid',
                selected_instance=str(target_p),
                config_revision=cfg_rev,
                discovery_generation=disc_gen,
                failure_code='SELECTED_INSTANCE_INVALID',
                failure_message=f'{aid} 已选中的 {ch.upper()} 实例已不存在（{target_p}），请重新检测。',
            )
        if ch == 'cli':
            if require_current_validation:
                outcome = validate_manual_path(aid, 'cli', target_p, desktop_paths=desktop_keys)
                if not outcome.ok:
                    return ResolvedInvocation(
                        agent_id=aid,
                        channel='cli',
                        target=str(target_p),
                        source=ch_src,
                        validation_status=outcome.validation_status,
                        selected_instance=str(target_p),
                        config_revision=cfg_rev,
                        discovery_generation=disc_gen,
                        failure_code=_map_outcome_failure_code(outcome, is_manual=False),
                        failure_message=outcome.error_message or f'{aid} 选中的 CLI 实例校验失效。',
                    )
            exe, prefix, req_rt, rt_ok = _build_cli_argv_prefix(target_p)
            if not rt_ok:
                return ResolvedInvocation(
                    agent_id=aid,
                    channel='cli',
                    target=str(target_p),
                    working_directory=str(target_p.parent),
                    required_runtime=req_rt,
                    runtime_available=False,
                    source=ch_src,
                    validation_status='missing_runtime',
                    selected_instance=str(target_p),
                    config_revision=cfg_rev,
                    discovery_generation=disc_gen,
                    failure_code='CLI_RUNTIME_MISSING',
                    failure_message=f'{aid} 的 CLI 缺少所需运行时（{req_rt}）。',
                )
            return ResolvedInvocation(
                agent_id=aid,
                channel='cli',
                executable=exe,
                argv_prefix=prefix,
                target=str(target_p),
                working_directory=str(target_p.parent),
                required_runtime=req_rt or (getattr(inst, 'cli_runtime_required', '') or ''),
                runtime_available=True,
                source=ch_src,
                validation_status=ch_status or 'verified',
                selected_instance=str(target_p),
                config_revision=cfg_rev,
                discovery_generation=disc_gen,
            )
        return ResolvedInvocation(
            agent_id=aid,
            channel='desktop',
            executable=str(target_p),
            argv_prefix=(str(target_p),),
            target=str(target_p),
            working_directory=str(target_p.parent),
            source=ch_src,
            validation_status=ch_status or 'verified',
            selected_instance=str(target_p),
            config_revision=cfg_rev,
            discovery_generation=disc_gen,
        )

    # 3. Discovery not yet initialized: respect explicit all-sources-disabled config, else legacy fallback
    if cfg is not None and cfg.sources and not any(cfg.sources.values()):
        if not cfg.scan_dirs:
            return ResolvedInvocation(
                agent_id=aid,
                channel=ch,
                config_revision=cfg_rev,
                failure_code='DISCOVERY_SOURCE_DISABLED',
                failure_message=f'{aid} 的自动发现来源已全部关闭且无手动路径。',
            )
        # Only custom scan_dirs are active: never fall back to PATH or default paths!
        try:
            from agent_discovery.resolver import discover_all
            fresh_only = discover_all(home=home, config=cfg, use_cache=False, save_cache=False, target_agent_id=aid)
            found_inst = fresh_only.installations.get(aid)
        except Exception:
            found_inst = None
        if found_inst is None or not getattr(found_inst, 'has_desktop' if ch == 'desktop' else 'has_cli', False):
            return ResolvedInvocation(
                agent_id=aid,
                channel=ch,
                config_revision=cfg_rev,
                failure_code='DISCOVERY_SOURCE_DISABLED',
                failure_message=f'{aid} 的自动发现来源已全部关闭且未在扫描目录中发现可用 {ch.upper()}。',
            )
        found_path = pathlib.Path(getattr(found_inst, 'desktop_exe' if ch == 'desktop' else 'cli_exe', ''))
        if ch == 'cli':
            exe, prefix, req_rt, rt_ok = _build_cli_argv_prefix(found_path)
            if not rt_ok:
                return ResolvedInvocation(
                    agent_id=aid,
                    channel='cli',
                    target=str(found_path),
                    working_directory=str(found_path.parent),
                    required_runtime=req_rt,
                    runtime_available=False,
                    source='custom_scan_dir',
                    validation_status='missing_runtime',
                    selected_instance=str(found_path),
                    config_revision=cfg_rev,
                    failure_code='CLI_RUNTIME_MISSING',
                    failure_message=f'{aid} 的 CLI 缺少所需运行时（{req_rt}）。',
                )
            return ResolvedInvocation(
                agent_id=aid,
                channel='cli',
                executable=exe,
                argv_prefix=prefix,
                target=str(found_path),
                working_directory=str(found_path.parent),
                required_runtime=req_rt,
                runtime_available=True,
                source='custom_scan_dir',
                validation_status='verified',
                selected_instance=str(found_path),
                config_revision=cfg_rev,
            )
        return ResolvedInvocation(
            agent_id=aid,
            channel='desktop',
            executable=str(found_path),
            argv_prefix=(str(found_path),),
            target=str(found_path),
            working_directory=str(found_path.parent),
            source='custom_scan_dir',
            validation_status='verified',
            selected_instance=str(found_path),
            config_revision=cfg_rev,
        )
    cands = _desktop_exe_candidates(aid) if ch == 'desktop' else _cli_exe_candidates(aid)
    hit = next((p for p in cands if p and p.is_file()), None)
    if hit is not None:
        if ch == 'cli':
            exe, prefix, req_rt, rt_ok = _build_cli_argv_prefix(hit)
            return ResolvedInvocation(
                agent_id=aid,
                channel='cli',
                executable=exe,
                argv_prefix=prefix,
                target=str(hit),
                working_directory=str(hit.parent),
                required_runtime=req_rt,
                runtime_available=rt_ok,
                source='fallback',
                validation_status='verified' if rt_ok else 'missing_runtime',
                selected_instance=str(hit),
                config_revision=cfg_rev,
            )
        return ResolvedInvocation(
            agent_id=aid,
            channel='desktop',
            executable=str(hit),
            argv_prefix=(str(hit),),
            target=str(hit),
            working_directory=str(hit.parent),
            source='fallback',
            validation_status='verified',
            selected_instance=str(hit),
            config_revision=cfg_rev,
        )
    return ResolvedInvocation(
        agent_id=aid,
        channel=ch,
        config_revision=cfg_rev,
        failure_code='DISCOVERY_NOT_INITIALIZED',
        failure_message=f'未找到 {aid} 的 {ch.upper()} 可执行文件。',
    )


_TOOL_ENV_DATA_ROOTS = {
    'codex': (('CODEX_HOME', ''),),
    'claude': (('CLAUDE_CONFIG_DIR', ''),),
    'pi': (('PI_CODING_AGENT_DIR', ''),),
    'opencode': (('OPENCODE_DATA_DIR', ''), ('XDG_DATA_HOME', 'opencode')),
    'kimi': (('KIMI_SHARE_DIR', ''),),
    'dsh': (('DSH_HOME', ''),),
    'gemini': (('GEMINI_CLI_HOME', '.gemini'),),
    'copilot': (('COPILOT_HOME', ''),),
    'goose': (('GOOSE_CONFIG_DIR', ''), ('XDG_CONFIG_HOME', 'goose')),
    'amp': (('XDG_CONFIG_HOME', 'amp'),),
    'crush': (('XDG_CONFIG_HOME', 'crush'),),
    'openclaw': (('OPENCLAW_STATE_DIR', ''),),
    'doubao': (('DOUBAO_USER_DATA_DIR', ''),),
}


def _expand_env_path(raw: str) -> pathlib.Path:
    text = os.path.expandvars(str(raw or '').strip().strip('"').strip("'"))
    if text.startswith('~/') or text.startswith('~\\'):
        return USER_HOME / text[2:]
    return pathlib.Path(text)


def resolve_agent_data_root(agent: str) -> pathlib.Path:
    """Resolve the agent's persistent config/session data root (respecting standard tool env vars)."""
    bench_env = os.environ.get('AGENT_BENCH_' + str(agent).upper().replace('-', '_') + '_ROOT', '').strip()
    if bench_env:
        base = _expand_env_path(bench_env)
        if agent == 'pi' and (base / 'agent').is_dir() and not (base / 'models.json').is_file():
            return base / 'agent'
        return base
    for env_name, suffix in _TOOL_ENV_DATA_ROOTS.get(agent, ()):
        raw = os.environ.get(env_name, '').strip()
        if not raw:
            continue
        base = _expand_env_path(raw)
        if suffix:
            sub = base / suffix
            return (sub if sub.is_dir() else base) if env_name == 'GEMINI_CLI_HOME' else sub
        if agent == 'pi' and (base / 'agent').is_dir() and not (base / 'models.json').is_file():
            return base / 'agent'
        return base
    data_roots = {
        'codex': USER_HOME / '.codex',
        'claude': USER_HOME / '.claude',
        'antigravity': USER_HOME / '.gemini/antigravity',
        'codebuddy': USER_HOME / '.codebuddy',
        'qoder': USER_HOME / '.qoder',
        'workbuddy': USER_HOME / '.workbuddy',
        'workbuddy-ai': USER_HOME / '.workbuddy-ai',
        'pi': USER_HOME / '.pi/agent',
        'opencode': USER_HOME / '.local/share/opencode',
        'dsh': USER_HOME / '.dsh',
        'zcode': USER_HOME / '.zcode',
        'trae-cn': USER_HOME / '.trae-cn',
        'ollama': USER_HOME / '.ollama',
    }
    if agent in data_roots:
        return data_roots[agent]
    spec = _generic_agent_spec(agent)
    if spec is not None:
        return spec.data_root
    return USER_HOME / '.pi/agent'


def resolve_desktop_executable(agent: str) -> pathlib.Path | None:
    """Resolve the authoritative Desktop executable from unified discovery (never silently overriding invalid manual paths)."""
    inv = resolve_agent_invocation(agent, 'desktop', purpose='desktop')
    if inv.executable and not inv.failure_code:
        return pathlib.Path(inv.executable)
    return None


def resolve_cli_invocation(agent: str) -> ResolvedInvocation:
    """Resolve structured CLI invocation from unified discovery (respecting manual invalid non-fallback)."""
    return resolve_agent_invocation(agent, 'cli', purpose='cli')


_DESKTOP_RUNTIME_AGENTS = frozenset({'qoder', 'workbuddy', 'workbuddy-ai', 'pi', 'zcode'})


def paths(agent):
    data_root = resolve_agent_data_root(agent)
    inst = _unified_installation(agent)
    primary_ch = 'desktop' if agent in _DESKTOP_RUNTIME_AGENTS else 'cli'
    inv = resolve_agent_invocation(agent, primary_ch, purpose='paths')
    if inv.failure_code.startswith('CONFIG_') or inv.failure_code == 'DISCOVERY_SOURCE_DISABLED':
        return pathlib.Path(''), data_root
    if inv.manual_override or inst is not None:
        if inv.target and not inv.failure_code:
            return pathlib.Path(inv.target), data_root
        if inv.manual_override:
            return pathlib.Path(''), data_root
        if primary_ch == 'cli' and inst is not None and getattr(inst, 'has_desktop', False) and getattr(inst, 'desktop_exe', ''):
            desk_inv = resolve_agent_invocation(agent, 'desktop', purpose='paths')
            if desk_inv.target and not desk_inv.failure_code:
                return pathlib.Path(desk_inv.target), data_root
        return pathlib.Path(''), data_root

    if agent == 'codex':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/OpenAI/Codex/bin/codex.exe',
            shutil.which('codex'),
        ], USER_HOME / 'AppData/Local/Programs/OpenAI/Codex/bin/codex.exe')
        return prog, data_root
    if agent == 'claude':
        prog = _first_existing([
            USER_HOME / 'AppData/Roaming/npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe',
            shutil.which('claude'),
        ], USER_HOME / 'AppData/Roaming/npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe')
        return prog, data_root
    if agent == 'antigravity':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/antigravity/Antigravity.exe',
            shutil.which('agy'),
        ], USER_HOME / 'AppData/Local/Programs/antigravity/Antigravity.exe')
        return prog, data_root
    if agent == 'codebuddy':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/codebuddy/bin/codebuddy.exe',
            shutil.which('codebuddy'),
        ], USER_HOME / 'AppData/Local/codebuddy/bin/codebuddy.exe')
        return prog, data_root
    if agent == 'qoder':
        return QODER_EXE, data_root
    if agent == 'workbuddy':
        return WORKBUDDY_EXE, data_root
    if agent == 'workbuddy-ai':
        return WORKBUDDY_AI_EXE, data_root
    if agent == 'pi':
        return pi_program(), data_root
    if agent == 'opencode':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/ai.opencode.desktop/OpenCode.exe',
            shutil.which('opencode'),
        ], USER_HOME / 'AppData/Local/Programs/ai.opencode.desktop/OpenCode.exe')
        return prog, data_root
    if agent == 'dsh':
        prog = _first_existing([
            DSH_EXE,
            USER_HOME / 'AppData/Local/Programs/DSH Desktop/DSH Desktop.exe',
            shutil.which('dsh'),
        ], DSH_EXE)
        return prog, data_root
    if agent == 'zcode':
        return ZCODE_EXE, data_root
    if agent == 'trae-cn':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/Trae CN/Trae CN.exe',
            USER_HOME / 'AppData/Local/Programs/Trae CN/bin/trae-cn.cmd',
        ], USER_HOME / 'AppData/Local/Programs/Trae CN/Trae CN.exe')
        return prog, data_root
    if agent == 'ollama':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/Ollama/ollama.exe',
            shutil.which('ollama'),
        ], USER_HOME / 'AppData/Local/Programs/Ollama/ollama.exe')
        return prog, data_root
    spec = _generic_agent_spec(agent)
    if spec is not None:
        return spec.executable, spec.data_root
    return pi_program(), data_root


def short_process(args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, encoding='utf-8',
                          errors='replace', creationflags=CREATE_FLAGS, **kwargs)


def _read_toml(path):
    p = pathlib.Path(path)
    if not p.is_file():
        return {}
    try:
        import tomllib
        return tomllib.loads(p.read_text('utf-8-sig', errors='replace'))
    except Exception:
        out = {}
        try:
            for line in p.read_text('utf-8-sig', errors='replace').splitlines():
                m = re.match(r'^\s*([A-Za-z0-9_]+)\s*=\s*"([^"]*)"', line)
                if m:
                    out[m.group(1)] = m.group(2)
        except OSError:
            pass
        return out


def _read_simple_yaml_model(path):
    """Minimal dependency-free reader for model/provider/context hints in YAML configs."""
    p = pathlib.Path(path)
    if not p.is_file():
        return {}
    try:
        lines = p.read_text('utf-8-sig', errors='replace').splitlines()
    except OSError:
        return {}
    out = {}
    in_provider = False
    prov_key = ''
    in_models = False
    models_indent = -1
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(raw) - len(raw.lstrip(' '))
        if indent == 0:
            in_provider = stripped == 'provider:'
            prov_key = ''
            in_models = False
            m_top = re.match(r'^(?:model|default_model|defaultModel)\s*:\s*["\']?([^"\'#\s]+)', stripped)
            if m_top and not out.get('model'):
                out['model'] = m_top.group(1)
            continue
        if not in_provider:
            continue
        if indent == 2 and stripped.endswith(':'):
            prov_key = stripped[:-1].strip().strip('"\'')
            in_models = False
            if prov_key and not out.get('provider'):
                out['provider'] = prov_key
        elif indent == 4 and stripped == 'models:':
            in_models = True
            models_indent = 6
        elif in_models and indent == models_indent and stripped.endswith(':'):
            mid = stripped[:-1].strip().strip('"\'')
            if mid and not out.get('model'):
                out['model'] = mid
        elif in_models and indent > models_indent:
            m_ctx = re.match(r'^context\s*:\s*(\d+)', stripped)
            if m_ctx and not out.get('context_window'):
                out['context_window'] = int(m_ctx.group(1))
            m_out = re.match(r'^output\s*:\s*(\d+)', stripped)
            if m_out and not out.get('max_output_tokens'):
                out['max_output_tokens'] = int(m_out.group(1))
    return out


def _read_dsh_default_model(home):
    for name in ('settings.yaml', 'settings.yaml.imported'):
        p = home / name
        if not p.is_file():
            continue
        try:
            text = p.read_text('utf-8-sig', errors='replace')
        except OSError:
            continue
        block = re.search(r'agent-default-model:\s*\|\s*\n((?:\s+.*\n?)+)', text)
        if not block:
            block = re.search(r'agent-default-model:\s*\n((?:\s+.*\n?)+)', text)
        if block:
            result = {}
            for line in block.group(1).splitlines():
                m = re.match(r'^\s*([A-Za-z0-9_-]+)\s*:\s*([^\s#]+)', line)
                if m:
                    result[m.group(1)] = m.group(2).strip('"\'')
            if result:
                return result, p
    return {}, home / 'settings.yaml.imported'


def _opencode_latest_session_meta(home):
    db = home / 'opencode.db'
    if not db.is_file():
        return {}
    try:
        with contextlib.closing(sqlite3.connect(f'file:{db.as_posix()}?mode=ro', uri=True, timeout=3)) as con:
            row = con.execute(
                'SELECT model, version, agent FROM session_v2 ORDER BY time_updated DESC LIMIT 1'
            ).fetchone()
            if not row:
                return {}
            model_raw, version, agent_mode = row
            model_obj = {}
            if isinstance(model_raw, str) and model_raw.strip().startswith('{'):
                try:
                    model_obj = json.loads(model_raw)
                except ValueError:
                    model_obj = {}
            return {
                'model': model_obj.get('id') or (model_raw if isinstance(model_raw, str) else ''),
                'provider': model_obj.get('providerID') or '',
                'effort': model_obj.get('variant') or '',
                'version': version or '',
                'agent_mode': agent_mode or '',
            }
    except Exception:
        return {}


def _ollama_local_models(home):
    manifests = home / 'models' / 'manifests'
    if not manifests.is_dir():
        return []
    found = []
    try:
        for p in manifests.rglob('*'):
            if p.is_file():
                rel = p.relative_to(manifests).parts
                if len(rel) >= 2:
                    found.append(f'{rel[-2]}:{rel[-1]}')
    except OSError:
        pass
    return sorted(set(found))


def _exe_file_version(program):
    if os.name != 'nt' or not pathlib.Path(program).is_file():
        return ''
    try:
        import ctypes
        p = str(program)
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(p, None)
        if not size:
            return ''
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(p, 0, size, buf):
            return ''
        val_ptr = ctypes.c_void_p()
        val_len = ctypes.c_uint()
        if not ver.VerQueryValueW(buf, '\\', ctypes.byref(val_ptr), ctypes.byref(val_len)):
            return ''

        class _VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ('dwSignature', ctypes.c_uint32),
                ('dwStrucVersion', ctypes.c_uint32),
                ('dwFileVersionMS', ctypes.c_uint32),
                ('dwFileVersionLS', ctypes.c_uint32),
            ]

        info = _VS_FIXEDFILEINFO.from_address(val_ptr.value)
        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        minor = info.dwFileVersionMS & 0xFFFF
        build = (info.dwFileVersionLS >> 16) & 0xFFFF
        if major or minor or build:
            return f'{major}.{minor}.{build}'
    except Exception:
        pass
    return ''


_MSIX_FAMILIES = {
    'codex': 'OpenAI.Codex_2p2nqsd0c76g0',
    'claude': 'Claude_pzs8sxrjxfjjc',
}


def _msix_package_version(family):
    if os.name != 'nt' or not family:
        return ''
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        count, length = ctypes.c_uint(), ctypes.c_uint()
        status = k32.GetPackagesByPackageFamily(
            family, ctypes.byref(count), None, ctypes.byref(length), None)
        if status not in (0, 122) or count.value == 0:
            return ''
        ptrs = (ctypes.c_wchar_p * count.value)()
        buf = ctypes.create_unicode_buffer(length.value)
        if k32.GetPackagesByPackageFamily(
                family, ctypes.byref(count), ptrs, ctypes.byref(length), buf) != 0:
            return ''
        full_name = str(ptrs[0] or '')
        parts = full_name.split('_')
        if len(parts) >= 2 and parts[1]:
            return parts[1][:80]
    except Exception:
        pass
    return ''


def _unified_installation(agent):
    if _AR is None or not hasattr(_AR, 'get_installation'):
        return None
    try:
        return _AR.get_installation(agent)
    except Exception:
        return None


def _desktop_exe_candidates(agent):
    local = pathlib.Path(os.getenv('LOCALAPPDATA') or USER_HOME / 'AppData/Local')
    programs = local / 'Programs'
    out = []
    inst = _unified_installation(agent)
    if inst is not None:
        if getattr(inst, 'manual_invalid', {}).get('desktop'):
            return []
        if getattr(inst, 'desktop_exe', ''):
            p = pathlib.Path(inst.desktop_exe)
            if p.is_file():
                return [p]
        return []
    spec = _generic_agent_spec(agent)
    if spec is not None:
        if spec.desktop_exe and spec.desktop_exe not in out:
            out.append(spec.desktop_exe)
        return out
    mapping = {
        'codex': [programs / 'Codex/Codex.exe', programs / 'OpenAI/Codex/Codex.exe'],
        'claude': [local / 'AnthropicClaude/claude.exe', programs / 'Claude/Claude.exe'],
        'antigravity': [programs / 'antigravity/Antigravity.exe'],
        'qoder': [QODER_EXE, programs / 'Qoder/Qoder.exe'],
        'codebuddy': [programs / 'CodeBuddy/CodeBuddy.exe', programs / 'CodeBuddy CN/CodeBuddy CN.exe'],
        'workbuddy': [WORKBUDDY_EXE, programs / 'WorkBuddy/WorkBuddy.exe'],
        'workbuddy-ai': [WORKBUDDY_AI_EXE, programs / 'WorkBuddyAI/WorkBuddyAI.exe'],
        'pi': [pi_program(), programs / 'Pi Agent Desktop/Pi Agent Desktop.exe'],
        'opencode': [programs / 'ai.opencode.desktop/OpenCode.exe'],
        'dsh': [DSH_EXE, programs / 'DSH Desktop/DSH Desktop.exe'],
        'zcode': [ZCODE_EXE, programs / 'ZCode/ZCode.exe'],
        'trae-cn': [programs / 'Trae CN/Trae CN.exe'],
        'ollama': [programs / 'Ollama/ollama app.exe'],
    }
    for p in mapping.get(agent, ()):
        if p is not None and p not in out:
            out.append(p)
    return out


def _first_line(out):
    text = ((getattr(out, 'stdout', '') or '').strip()
            or (getattr(out, 'stderr', '') or '').strip())
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), '')


def desktop_version(agent):
    """Read the Desktop app version independently from any CLI binary."""
    try:
        desk_exe = next((p for p in _desktop_exe_candidates(agent) if p and p.is_file()), None)
        if agent == 'qoder' and desk_exe:
            ver_dir = desk_exe.parent / '.qoder-versions'
            if ver_dir.is_dir():
                versions = sorted([p.name for p in ver_dir.iterdir() if p.is_dir()], reverse=True)
                if versions:
                    return versions[0][:80]
            return _exe_file_version(desk_exe) or ''
        if agent == 'antigravity' and desk_exe:
            vf = desk_exe.parent / 'version'
            if vf.is_file():
                v = vf.read_text('utf-8', errors='replace').strip()
                if v:
                    return v[:80]
            return _exe_file_version(desk_exe) or ''
        if agent == 'trae-cn' and desk_exe:
            mf = read_json(desk_exe.parent / 'manifest.json', {})
            if mf.get('appVersion'):
                return str(mf['appVersion'])[:80]
            return _exe_file_version(desk_exe) or ''
        if desk_exe:
            v = _exe_file_version(desk_exe)
            if v:
                return v
        fam = _MSIX_FAMILIES.get(agent)
        if fam:
            return _msix_package_version(fam)
        return ''
    except Exception:
        return ''


def _cli_exe_candidates(agent):
    local = pathlib.Path(os.getenv('LOCALAPPDATA') or USER_HOME / 'AppData/Local')
    roaming = pathlib.Path(os.getenv('APPDATA') or USER_HOME / 'AppData/Roaming')
    programs = local / 'Programs'
    cands = []
    inst = _unified_installation(agent)
    if inst is not None:
        if getattr(inst, 'manual_invalid', {}).get('cli'):
            return []
        if getattr(inst, 'cli_exe', ''):
            p = pathlib.Path(inst.cli_exe)
            if p.is_file():
                return [p]
        return []
    spec = _generic_agent_spec(agent)
    if spec is not None:
        if spec.cli_exe and spec.cli_exe not in cands:
            cands.append(spec.cli_exe)
        return cands
    mapping = {
        'codex': [programs / 'OpenAI/Codex/bin/codex.exe'],
        'claude': [USER_HOME / '.local/bin/claude.exe', roaming / 'npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe'],
        'codebuddy': [local / 'codebuddy/bin/codebuddy.exe'],
        'antigravity': [local / 'agy/bin/agy.exe'],
        'opencode': [programs / 'ai.opencode.desktop/resources/opencode-cli.exe', USER_HOME / '.opencode/bin/opencode.exe'],
        'trae-cn': [programs / 'TraeCLI/bin/traecli.cmd'],
        'ollama': [programs / 'Ollama/ollama.exe'],
        'dsh': [local / 'deepseek-harness/bin/dsh.cmd'],
        'qoder': [],
    }
    cmds = {
        'codex': ('codex',), 'claude': ('claude',), 'codebuddy': ('codebuddy',),
        'antigravity': ('agy',), 'opencode': ('opencode', 'opencode-cli'),
        'trae-cn': ('traecli', 'trae-cli'), 'ollama': ('ollama',),
        'dsh': ('dsh', 'dsh-tui'), 'qoder': ('qodercli',),
        'workbuddy': ('workbuddy',), 'workbuddy-ai': ('workbuddy-ai',),
        'zcode': ('zcode',), 'pi': ('pi',),
    }
    for p in mapping.get(agent, ()):
        if p not in cands:
            cands.append(p)
    for cmd in cmds.get(agent, ()):
        found = shutil.which(cmd)
        if found:
            p = pathlib.Path(found)
            if p not in cands:
                cands.append(p)
    return cands


def cli_version(agent):
    """Read the CLI binary version independently from any Desktop GUI executable."""
    program, home = paths(agent)
    try:
        spec = _generic_agent_spec(agent)
        if spec is not None:
            if spec.cli_exe and spec.cli_exe.is_file():
                vargs = list(spec.version_args) if spec.version_args else ['--version']
                first = _first_line(short_process([str(spec.cli_exe), *vargs], timeout=8))
                return first[:120] if first else '未报告'
            return ''
        if agent == 'opencode':
            cli_dir = USER_HOME / 'AppData/Roaming/ai.opencode.desktop/cli'
            if cli_dir.is_dir():
                vers = sorted([p.name for p in cli_dir.iterdir() if p.is_dir()], reverse=True)
                if vers:
                    return vers[0].split('-', 1)[0]
            cli_exe = next((p for p in _cli_exe_candidates(agent) if p.is_file()), None)
            if cli_exe:
                first = _first_line(short_process([str(cli_exe), '--version'], timeout=8))
                if first:
                    return first[:120]
            meta = _opencode_latest_session_meta(home)
            if meta.get('version'):
                return str(meta['version'])
            return ''
        if agent == 'pi':
            settings = read_json(home / 'settings.json', {})
            if settings.get('lastChangelogVersion'):
                return str(settings['lastChangelogVersion'])
            cli_exe = next((p for p in _cli_exe_candidates(agent) if p.is_file()), None)
            if cli_exe:
                first = _first_line(short_process([str(cli_exe), '--version'], timeout=8))
                if first:
                    return first[:120]
            if program.is_file():
                env = {**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}
                out = short_process([str(program), str(pi_cli_bundle(program)), '--version'], env=env, timeout=10)
                first = _first_line(out)
                if first:
                    return first[:200]
            return ''
        if agent == 'ollama':
            cli_exe = next((p for p in _cli_exe_candidates(agent) if p.is_file()), program if program.is_file() else None)
            if not cli_exe:
                return ''
            out = short_process([str(cli_exe), '--version'], timeout=6)
            combined = (out.stdout or '') + ' ' + (out.stderr or '')
            m = re.search(r'version is\s+([0-9][^\s]+)', combined, re.I)
            return m.group(1) if m else (combined.strip()[:80] or '未报告')
        if agent in ('qoder', 'antigravity', 'trae-cn', 'workbuddy', 'workbuddy-ai', 'zcode', 'dsh'):
            desk_set = {p.resolve() for p in _desktop_exe_candidates(agent) if p and p.is_file()}
            cli_exe = next((p for p in _cli_exe_candidates(agent) if p.is_file() and p.resolve() not in desk_set), None)
            if not cli_exe:
                return ''
            first = _first_line(short_process([str(cli_exe), '--version'], timeout=8))
            return first[:120] if first else ''
        cli_exe = next((p for p in _cli_exe_candidates(agent) if p.is_file()), program if program.is_file() else None)
        if not cli_exe or not cli_exe.is_file():
            return ''
        first = _first_line(short_process([str(cli_exe), '--version'], timeout=8))
        return first[:200] if first else '未报告'
    except Exception:
        return '未报告'


def skill_info(agent):
    _, home = paths(agent)
    rule_map = {
        'claude': home / 'CLAUDE.md',
        'codebuddy': home / 'CODEBUDDY.md',
        'qoder': home / 'rules/global-tool-recovery-and-mirror-skills.md',
        'antigravity': USER_HOME / '.gemini/config/AGENTS.md',
    }
    rule = rule_map.get(agent, home / 'AGENTS.md')
    skills_dir = (USER_HOME / '.gemini/config/skills') if agent == 'antigravity' else (home / 'skills')
    text = rule.read_text('utf-8-sig', errors='replace') if rule.exists() else ''
    result = []
    for name in SKILLS:
        p = skills_dir / name / 'SKILL.md'
        result.append({'name': name, 'present': p.is_file(), 'global_rule': name in text,
                       'path': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None})
    return result


def _catalog_entry(model_id):
    if not model_id:
        return {}
    needle = str(model_id).strip().lower()
    tail = needle.split('/', 1)[-1].split(':', 1)[-1]
    seen = set()
    for cat_path in (APP_HOME / 'data/model-catalog.json', pathlib.Path(__file__).resolve().parent / 'data/model-catalog.json'):
        key = str(cat_path.resolve())
        if key in seen or not cat_path.is_file():
            continue
        seen.add(key)
        catalog = read_json(cat_path, {})
        for m in catalog.get('data', []):
            ident = str(m.get('id') or '').lower()
            if ident in (needle, tail):
                return m
    return {}


def _parse_int_ctx(raw):
    try:
        val = int(raw or 0)
    except (TypeError, ValueError):
        return None
    return val if val >= 1024 else None


def _parse_env_ctx(raw, base_window=None):
    text = str(raw or '').strip().lower()
    if not text:
        return None
    m_pct = re.fullmatch(r'(\d+(?:\.\d+)?)\s*%', text)
    if m_pct and base_window:
        pct = float(m_pct.group(1))
        if 5.0 <= pct <= 100.0:
            return int(round(base_window * pct / 100.0))
    m_num = re.fullmatch(r'(\d+(?:\.\d+)?)\s*([km])?', text)
    if m_num:
        num = float(m_num.group(1))
        unit = m_num.group(2)
        mult = 1_048_576 if unit == 'm' else (1_024 if unit == 'k' else 1)
        val = int(round(num * mult))
        if val >= 1024:
            return val
    return None


def _ollama_local_context(home, model_id):
    if not model_id:
        return None
    raw = str(model_id).strip()
    repo, tag = raw.rsplit(':', 1) if ':' in raw else (raw, 'latest')
    parts = repo.split('/')
    rel_candidates = (
        (pathlib.Path('registry.ollama.ai') / 'library' / repo / tag, pathlib.Path(repo) / tag)
        if '/' not in repo
        else (pathlib.Path('registry.ollama.ai').joinpath(*parts, tag), pathlib.Path(*parts, tag))
    )
    manifests = pathlib.Path(home) / 'models/manifests'
    blobs = pathlib.Path(home) / 'models/blobs'
    for rel in rel_candidates:
        mp = manifests / rel
        if not mp.is_file():
            continue
        manifest = read_json(mp, {})
        if not isinstance(manifest, dict):
            continue
        for layer in manifest.get('layers') or []:
            if isinstance(layer, dict) and str(layer.get('mediaType') or '') == 'application/vnd.ollama.image.params':
                digest = str(layer.get('digest') or '').replace(':', '-')
                blob = blobs / digest if digest else None
                if blob and blob.is_file():
                    params = read_json(blob, {})
                    raw_ctx = params.get('num_ctx') if isinstance(params, dict) else None
                    if isinstance(raw_ctx, list) and raw_ctx:
                        raw_ctx = raw_ctx[-1]
                    val = _parse_int_ctx(raw_ctx)
                    if val:
                        return val
        cfg_obj = manifest.get('config')
        if isinstance(cfg_obj, dict) and cfg_obj.get('digest'):
            blob = blobs / str(cfg_obj['digest']).replace(':', '-')
            if blob.is_file():
                cfg = read_json(blob, {})
                if isinstance(cfg, dict):
                    for k in ('context_length', 'contextWindow', 'num_ctx'):
                        val = _parse_int_ctx(cfg.get(k))
                        if val:
                            return val
    return None


def _opencode_config_limits(cfg, prov_key, req_model):
    if not isinstance(cfg, dict):
        return None, None
    needle = _strip_model_prefix(req_model).lower() if req_model else ''
    raw_needle = str(req_model or '').strip().lower()
    provs = cfg.get('provider') or cfg.get('providers') or {}
    if isinstance(provs, dict):
        ordered = []
        if prov_key and isinstance(provs.get(prov_key), dict):
            ordered.append((prov_key, provs[prov_key]))
        for pk, pv in provs.items():
            if pk != prov_key and isinstance(pv, dict):
                ordered.append((pk, pv))
        for pk, prov in ordered:
            models_obj = prov.get('models')
            if isinstance(models_obj, dict):
                for mid, mcfg in models_obj.items():
                    if not isinstance(mcfg, dict):
                        continue
                    mid_l = str(mid).lower()
                    if needle and mid_l not in (needle, raw_needle) and _strip_model_prefix(mid).lower() != needle:
                        continue
                    lim = mcfg.get('limit') if isinstance(mcfg.get('limit'), dict) else {}
                    ctx = _parse_int_ctx(lim.get('context') or mcfg.get('contextWindow') or mcfg.get('context_window'))
                    out = _parse_int_ctx(lim.get('output') or mcfg.get('maxOutputTokens') or mcfg.get('max_output_tokens'))
                    if ctx or out:
                        return ctx, out
            elif isinstance(models_obj, list):
                for mcfg in models_obj:
                    if not isinstance(mcfg, dict):
                        continue
                    mid = str(mcfg.get('id') or mcfg.get('model') or '').strip()
                    if needle and mid.lower() not in (needle, raw_needle) and _strip_model_prefix(mid).lower() != needle:
                        continue
                    lim = mcfg.get('limit') if isinstance(mcfg.get('limit'), dict) else {}
                    ctx = _parse_int_ctx(lim.get('context') or mcfg.get('contextWindow') or mcfg.get('context_window'))
                    out = _parse_int_ctx(lim.get('output') or mcfg.get('maxOutputTokens') or mcfg.get('max_output_tokens'))
                    if ctx or out:
                        return ctx, out
    lim = cfg.get('limit') if isinstance(cfg.get('limit'), dict) else {}
    return (
        _parse_int_ctx(lim.get('context') or cfg.get('contextWindow') or cfg.get('context_window')),
        _parse_int_ctx(lim.get('output') or cfg.get('maxOutputTokens') or cfg.get('max_output_tokens')),
    )


import context_window_store as _CWS

_CTX_SOURCE_RANK = dict(_CWS.SOURCE_RANK)


def _strip_model_prefix(raw):
    text = str(raw or '').strip()
    if '/' in text:
        return text.split('/', 1)[1]
    if ':' in text:
        return text.split(':', 1)[1]
    return text


def _same_model_identity(a, b, agent=''):
    """Conservative model ownership comparison: never merge uncertain aliases or distinct tags."""
    a_s = str(a or '').strip().lower()
    b_s = str(b or '').strip().lower()
    if not a_s or not b_s or a_s == '—' or b_s == '—':
        return False
    if a_s == b_s:
        return True
    akey = str(agent or '').strip().lower()
    if akey == 'ollama':
        a_base = a_s.split('/', 1)[1] if '/' in a_s else a_s
        b_base = b_s.split('/', 1)[1] if '/' in b_s else b_s
        if '/' in a_s and '/' in b_s and a_s.split('/', 1)[0] != b_s.split('/', 1)[0]:
            return False
        return a_base.removesuffix(':latest') == b_base.removesuffix(':latest')
    a_has_slash = '/' in a_s
    b_has_slash = '/' in b_s
    if a_has_slash and b_has_slash:
        return False
    if a_has_slash != b_has_slash:
        a_tail = a_s.split('/', 1)[1] if a_has_slash else a_s
        b_tail = b_s.split('/', 1)[1] if b_has_slash else b_s
        return a_tail == b_tail
    return False


def _canonical_endpoint_key(url):
    """Normalize an endpoint URL including path while stripping userinfo, query, and fragment."""
    return _CWS.endpoint_url_key(url)


def _pick_custom_model_list(data, wanted_id):
    models = data.get('models', []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    wanted = _strip_model_prefix(wanted_id).lower()
    for m in models:
        if isinstance(m, dict) and str(m.get('id') or '').lower() == wanted:
            return m
    for m in models:
        if isinstance(m, dict) and m.get('id'):
            return m
    return {}


def model_snapshot(agent, with_hash=True):
    program, home = paths(agent)
    source = home
    provider_name = ''
    protocol = ''
    endpoint = None
    selected = ''
    req_model = ''
    context = None
    context_source = 'unknown'
    output = None
    effort = None
    thinking_mode = None
    runtime_params = {}
    capabilities = None

    has_config = False
    if agent == 'codex':
        source = home / 'config.toml'
        has_config = source.is_file()
        cfg = _read_toml(source) if has_config else {}
        req_model = str(cfg.get('model') or '').strip()
        selected = req_model
        if has_config or req_model:
            provider_name = cfg.get('model_provider') or 'OpenAI'
            protocol = 'OpenAI Responses'
        effort = cfg.get('model_reasoning_effort') or cfg.get('reasoning_effort')
        cfg_ctx = _parse_int_ctx(cfg.get('model_context_window') or cfg.get('model_auto_compact_token_limit'))
        if cfg_ctx:
            context = cfg_ctx
            context_source = 'config'
        env_ctx = _parse_env_ctx(os.environ.get('CODEX_MODEL_CONTEXT_WINDOW'), context)
        if env_ctx:
            context = env_ctx
            context_source = 'env'
        if cfg.get('service_tier'):
            runtime_params['service_tier'] = cfg['service_tier']
        if cfg.get('approval_policy'):
            runtime_params['approval'] = cfg['approval_policy']
        if cfg.get('sandbox_mode'):
            runtime_params['sandbox'] = cfg['sandbox_mode']
    elif agent == 'codebuddy':
        settings_path = home / 'settings.json'
        models_path = home / 'models.json'
        has_config = settings_path.is_file() or models_path.is_file()
        settings = read_json(settings_path, {}) if settings_path.is_file() else {}
        source = models_path if models_path.is_file() else settings_path
        selected = str(settings.get('model') or '').strip()
        req_model = _strip_model_prefix(selected) if selected else ''
        model = _pick_custom_model_list(read_json(models_path, {}), req_model) if models_path.is_file() else {}
        if not req_model and model.get('id'):
            req_model = str(model['id']).strip()
            selected = 'custom-local:' + req_model
        endpoint = model.get('url')
        if has_config or req_model:
            protocol = 'OpenAI Chat Completions'
            provider_name = model.get('vendor') or ('OpenCode Go' if 'opencode.ai' in str(endpoint or '') else ('Custom' if req_model else ''))
        context = _parse_int_ctx(model.get('maxInputTokens') or model.get('contextWindow') or settings.get('autoCompactWindow'))
        if context:
            context_source = 'config'
        output = _parse_int_ctx(model.get('maxOutputTokens'))
        effort = settings.get('reasoningEffort') or (model.get('reasoning') or {}).get('defaultEffort')
        if model.get('supportsReasoning'):
            thinking_mode = 'enabled'
        if model:
            capabilities = {
                'tools': bool(model['supportsToolCall']) if 'supportsToolCall' in model else None,
                'reasoning': bool(model['supportsReasoning']) if 'supportsReasoning' in model else None,
            }
    elif agent == 'claude':
        source = home / 'settings.json'
        local_source = home / 'settings.local.json'
        has_config = source.is_file() or local_source.is_file()
        settings = read_json(source, {}) if source.is_file() else {}
        local_settings = read_json(local_source, {}) if local_source.is_file() else {}
        if isinstance(local_settings, dict) and local_settings:
            merged_env = dict(settings.get('env') or {})
            if isinstance(local_settings.get('env'), dict):
                merged_env.update(local_settings['env'])
            settings = {**settings, **local_settings, 'env': merged_env}
        env = settings.get('env') or {}
        req_model = str(settings.get('model') or env.get('ANTHROPIC_MODEL') or '').strip()
        selected = req_model
        endpoint = env.get('ANTHROPIC_BASE_URL')
        if has_config or req_model:
            protocol = 'Anthropic Messages'
            provider_name = 'OpenCode Go' if 'opencode.ai' in str(endpoint or '') else 'Anthropic'
        m_br = re.search(r'\[(\d+(?:\.\d+)?)\s*([km])\]', req_model.lower())
        if m_br:
            context = int(round(float(m_br.group(1)) * (1_000_000 if m_br.group(2) == 'm' else 1_000)))
            context_source = 'config'
        cfg_ctx = _parse_int_ctx(env.get('CLAUDE_CODE_MAX_CONTEXT_TOKENS') or settings.get('autoCompactWindow') or settings.get('maxContextTokens'))
        if cfg_ctx and not context:
            context = cfg_ctx
            context_source = 'config'
        env_ctx = _parse_env_ctx(os.environ.get('CLAUDE_CODE_MAX_CONTEXT_TOKENS'), context)
        if env_ctx:
            context = env_ctx
            context_source = 'env'
        output = _parse_int_ctx(env.get('CLAUDE_CODE_MAX_OUTPUT_TOKENS') or os.environ.get('CLAUDE_CODE_MAX_OUTPUT_TOKENS'))
        effort = settings.get('effortLevel') or env.get('CLAUDE_CODE_EFFORT_LEVEL')
        if settings.get('alwaysThinkingEnabled'):
            thinking_mode = 'always'
            runtime_params['thinking'] = 'always'
    elif agent == 'antigravity':
        source = home.parent / 'config/config.json'
        if not source.is_file():
            source = USER_HOME / '.gemini/config/config.json'
        has_config = source.is_file()
        cfg = read_json(source, {}) if has_config else {}
        user_settings = cfg.get('userSettings') or {}
        req_model = str(user_settings.get('defaultModel') or '').strip()
        selected = req_model
        if has_config or req_model:
            provider_name = 'Google Antigravity'
            protocol = 'Gemini Agent RPC'
            low_m = req_model.lower()
            for eff_k in ('xhigh', 'high', 'medium', 'low'):
                if low_m.endswith('-' + eff_k) or f'({eff_k})' in low_m:
                    effort = eff_k
                    break
        for ctx_key in ('contextWindow', 'maxContextTokens', 'autoCompactWindow', 'autoCompactLimit', 'modelContextWindow'):
            val = _parse_int_ctx(user_settings.get(ctx_key) or cfg.get(ctx_key))
            if val:
                context = val
                context_source = 'config'
                break
        env_ctx = _parse_env_ctx(os.environ.get('AGY_CLI_AUTO_COMPACT_OVERRIDE'), context)
        if env_ctx:
            context = env_ctx
            context_source = 'env'
        if user_settings.get('autoExecutionPolicy'):
            runtime_params['auto_exec'] = str(user_settings['autoExecutionPolicy']).rsplit('_', 1)[-1].lower()
    elif agent == 'qoder':
        source = home / 'settings.json'
        has_config = source.is_file()
        settings = read_json(source, {}) if has_config else {}
        model_cfg = settings.get('model') if isinstance(settings.get('model'), dict) else {}
        selected = str(model_cfg.get('name') or '').strip()
        req_model = _strip_model_prefix(selected) if selected else ''
        prov_key = selected.split('/', 1)[0] if '/' in selected else ''
        provider = (settings.get('providers') or {}).get(prov_key) if prov_key else {}
        if not provider and has_config:
            provider = (settings.get('providers') or {}).get('opencode-go') or {}
        model = next((m for m in provider.get('models', []) if req_model and m.get('model') == req_model), {})
        endpoint = provider.get('baseUrl')
        if has_config or req_model:
            protocol = provider.get('protocol') or ('OpenAI Chat Completions' if (req_model or provider) else '')
            provider_name = 'OpenCode Go' if prov_key == 'opencode-go' else (prov_key or ('OpenCode Go' if provider else ''))
        context = _parse_int_ctx(model.get('contextWindow') or model.get('maxInputTokens'))
        if context:
            context_source = 'config'
        output = _parse_int_ctx(model.get('maxOutputTokens'))
        prefs = (model_cfg.get('preferences') or {}).get(selected) or {} if selected else {}
        effort = (prefs.get('reasoning') or {}).get('effort')
        if (prefs.get('reasoning') or {}).get('enabled') is True:
            thinking_mode = 'enabled'
    elif agent in ('workbuddy', 'workbuddy-ai'):
        models_path = home / 'models.json'
        settings_path = home / 'settings.json'
        has_config = models_path.is_file() or settings_path.is_file()
        source = models_path if models_path.is_file() else settings_path
        settings = read_json(settings_path, {}) if settings_path.is_file() else {}
        model = _pick_custom_model_list(read_json(models_path, []), settings.get('model') or '') if models_path.is_file() else {}
        req_model = str(model.get('id') or settings.get('model') or '').strip()
        selected = ('custom-local:' + req_model) if req_model else ''
        endpoint = model.get('url')
        if has_config or req_model:
            protocol = 'OpenAI Chat Completions' if endpoint else 'WorkBuddy Cloud'
            provider_name = model.get('vendor') or ('WorkBuddy 云端' if agent == 'workbuddy' else 'WorkBuddy AI Cloud')
        context = _parse_int_ctx(model.get('maxInputTokens') or model.get('contextWindow') or settings.get('autoCompactWindow'))
        if context:
            context_source = 'config'
        output = _parse_int_ctx(model.get('maxOutputTokens'))
        effort = (model.get('reasoning') or {}).get('defaultEffort')
        if model.get('supportsReasoning'):
            thinking_mode = 'enabled'
        if model:
            capabilities = {
                'tools': bool(model['supportsToolCall']) if 'supportsToolCall' in model else None,
                'reasoning': bool(model['supportsReasoning']) if 'supportsReasoning' in model else None,
            }
    elif agent == 'pi':
        models_path = home / 'models.json'
        settings_path = home / 'settings.json'
        has_config = models_path.is_file() or settings_path.is_file()
        source = models_path if models_path.is_file() else settings_path
        settings = read_json(settings_path, {}) if settings_path.is_file() else {}
        prov_key = str(settings.get('defaultProvider') or '').strip()
        req_model = str(settings.get('defaultModel') or '').strip()
        selected = f'{prov_key}/{req_model}' if (prov_key and req_model) else req_model
        provider = ((read_json(models_path, {}).get('providers') or {}).get(prov_key) or {}) if (models_path.is_file() and prov_key) else {}
        model = next((m for m in provider.get('models', []) if req_model and m.get('id') == req_model), {})
        endpoint = provider.get('baseUrl') or model.get('baseUrl')
        if has_config or req_model:
            protocol = provider.get('api') or model.get('api') or ('openai-completions' if req_model else '')
            provider_name = 'OpenCode Go' if prov_key == 'opencode-go' else prov_key
        context = _parse_int_ctx(model.get('contextWindow'))
        if context:
            context_source = 'config'
        output = _parse_int_ctx(model.get('maxTokens'))
        effort = (settings.get('modelThinkingLevels') or {}).get(selected) or settings.get('defaultThinkingLevel')
        if isinstance(model.get('samplingParams'), dict):
            for k, v in model['samplingParams'].items():
                if v is not None and k not in ('max_tokens', 'maxTokens'):
                    runtime_params[k] = v
        if model.get('reasoning'):
            thinking_mode = 'enabled'
    elif agent == 'opencode':
        cfg_file = home / 'opencode.json'
        if not cfg_file.is_file():
            cfg_file = USER_HOME / '.config/opencode/opencode.json'
        has_cfg_file = cfg_file.is_file()
        cfg = read_json(cfg_file, {}) if has_cfg_file else {}
        meta = _opencode_latest_session_meta(home)
        has_config = has_cfg_file or (home / 'opencode.db').is_file()
        source = cfg_file if has_cfg_file else (home / 'opencode.db')
        req_model = str(cfg.get('model') or '').strip()
        prov_key = str(meta.get('provider') or ('opencode-go' if req_model else ''))
        selected = f'{prov_key}/{req_model}' if prov_key and req_model else req_model
        if has_config or req_model:
            provider_name = 'OpenCode Go' if prov_key == 'opencode-go' else (prov_key or 'OpenCode')
            protocol = 'OpenCode Agent SDK'
        oc_ctx, oc_out = _opencode_config_limits(cfg, prov_key, req_model or meta.get('model'))
        if oc_ctx:
            context = oc_ctx
            context_source = 'config'
        if oc_out:
            output = oc_out
        effort = meta.get('effort') or None
        if meta.get('agent_mode'):
            runtime_params['agent_mode'] = meta['agent_mode']
    elif agent == 'dsh':
        dsh_def, source = _read_dsh_default_model(home)
        has_config = bool(source and pathlib.Path(source).is_file())
        req_model = str(dsh_def.get('model') or '').strip()
        if has_config or req_model:
            provider_name = dsh_def.get('provider') or 'DeepSeek Official'
            protocol = 'DeepSeek Harness'
        selected = f'{provider_name}/{req_model}' if (provider_name and req_model) else req_model
        context = _parse_int_ctx(dsh_def.get('contextWindow') or dsh_def.get('context_window') or dsh_def.get('maxContextTokens'))
        if context:
            context_source = 'config'
        output = _parse_int_ctx(dsh_def.get('maxOutputTokens') or dsh_def.get('maxTokens'))
        effort = dsh_def.get('reasoningEffort')
        thinking_mode = 'enabled' if effort and effort not in ('none', 'off') else None
    elif agent == 'zcode':
        source = home / 'v2/provider_config.json'
        has_config = source.is_file()
        cfg = (read_json(source, {}).get('config') or {}) if has_config else {}
        sel = cfg.get('defaultModelSelection') or {}
        req_model = str(sel.get('modelId') or '').strip()
        if has_config or req_model:
            provider_name = str(sel.get('providerId') or 'ZCode')
            protocol = 'ZCode Agent API'
        selected = f'{provider_name}/{req_model}' if (provider_name and req_model) else req_model
        thinking_mode = 'enabled' if read_json(home / 'v2/setting.json', {}).get('messageStreamShowReasoning') else None
    elif agent == 'trae-cn':
        source = USER_HOME / 'AppData/Roaming/Trae CN/User/settings.json'
        has_config = source.is_file()
        settings = read_json(source, {}) if has_config else {}
        manifest = read_json(program.parent / 'manifest.json', {}) if program.is_file() else {}
        req_model = str(settings.get('trae.model') or settings.get('model') or '').strip()
        selected = req_model
        if has_config or req_model:
            provider_name = 'Trae CN Cloud'
            protocol = 'Trae IDE Agent'
        if manifest.get('channel'):
            runtime_params['channel'] = manifest['channel']
    elif agent == 'ollama':
        source = home / 'models/manifests'
        local_models = _ollama_local_models(home)
        has_config = source.is_dir() and bool(local_models)
        if has_config:
            provider_name = 'Ollama Local'
            protocol = 'Ollama REST / OpenAI'
            ollama_host = os.environ.get('OLLAMA_HOST', '').strip()
            if ollama_host:
                endpoint = ollama_host if '://' in ollama_host else f'http://{ollama_host}'
            else:
                endpoint = 'http://127.0.0.1:11434'
        req_model = local_models[0] if local_models else ''
        selected = req_model
        local_ctx = _ollama_local_context(home, req_model) if req_model else None
        if local_ctx:
            context = local_ctx
            context_source = 'config'
        env_ctx = _parse_env_ctx(os.environ.get('OLLAMA_CONTEXT_LENGTH'), context)
        if env_ctx:
            context = env_ctx
            context_source = 'env'
        runtime_params['local_models'] = len(local_models)
    else:
        gen_spec = _generic_agent_spec(agent)
        if gen_spec is not None:
            # Never populate configured model from catalog presets; read real config files only.
            req_model = ''
            source = home
            for rel in gen_spec.config_files:
                cfg_path = home / rel
                if not cfg_path.is_file():
                    continue
                has_config = True
                source = cfg_path
                suffix = cfg_path.suffix.lower()
                if suffix in ('.yaml', '.yml'):
                    cfg_data = _read_simple_yaml_model(cfg_path)
                elif suffix == '.toml':
                    cfg_data = _read_toml(cfg_path)
                else:
                    cfg_data = read_json(cfg_path, {})
                if isinstance(cfg_data, dict):
                    mval = cfg_data.get('model') or cfg_data.get('default_model') or cfg_data.get('defaultModel')
                    if not mval and isinstance(cfg_data.get('lastUsedModel'), dict):
                        mval = cfg_data['lastUsedModel'].get('modelId') or cfg_data['lastUsedModel'].get('id')
                    if isinstance(mval, dict):
                        mval = mval.get('name') or mval.get('id') or mval.get('model')
                    if isinstance(mval, str) and mval.strip() and not req_model:
                        req_model = mval.strip()
                    pval = cfg_data.get('provider') or cfg_data.get('default_provider') or cfg_data.get('defaultProvider')
                    if isinstance(pval, str) and pval.strip():
                        provider_name = pval.strip()
                    ep = cfg_data.get('base_url') or cfg_data.get('baseUrl') or cfg_data.get('endpoint')
                    if isinstance(ep, str) and ep.strip():
                        endpoint = ep.strip()
                    ef = cfg_data.get('reasoning_effort') or cfg_data.get('reasoningEffort')
                    if isinstance(ef, str) and ef.strip():
                        effort = ef.strip()
                    if not context:
                        c_val = _parse_int_ctx(cfg_data.get('context_window') or cfg_data.get('contextWindow'))
                        if c_val:
                            context = c_val
                            context_source = 'config'
                    if not output and isinstance(cfg_data.get('max_output_tokens'), int):
                        output = cfg_data['max_output_tokens']
                    # Rich TOML [models."<id>"] metadata (e.g. Kimi Code config.toml)
                    models_tbl = cfg_data.get('models')
                    if req_model and isinstance(models_tbl, dict) and isinstance(models_tbl.get(req_model), dict):
                        mt = models_tbl[req_model]
                        if not context:
                            c_val = _parse_int_ctx(mt.get('max_context_size') or mt.get('context_window') or mt.get('contextWindow'))
                            if c_val:
                                context = c_val
                                context_source = 'config'
                        if not effort and isinstance(mt.get('default_effort'), str):
                            effort = mt['default_effort']
                if req_model:
                    break
            if has_config or req_model:
                provider_name = provider_name or gen_spec.provider or gen_spec.label
                protocol = protocol or gen_spec.protocol or 'Generic CLI'
            selected = req_model
            runtime_params['discovery_source'] = gen_spec.source

    offered = _catalog_entry(req_model)
    if offered:
        limits = offered.get('limit') or {}
        if not context and limits.get('context'):
            context = limits['context']
            context_source = 'endpoint'
        if not output and limits.get('output'):
            output = limits['output']
        if capabilities is None:
            capabilities = offered.get('capabilities')

    gen_spec = _generic_agent_spec(agent)
    adapter_desc = ('isolated config snapshot / upstream usage relay' if gen_spec is None else ('declarative CLI manifest' if gen_spec.source == 'manifest' else 'generic local CLI / auto-discovered'))
    is_installed = program.is_file() or bool(gen_spec and gen_spec.installed)
    snapshot = {
        'agent': agent,
        'label': agent_label(agent),
        'kind': agent_kind(agent),
        'executable': str(program),
        'installed': is_installed,
        'has_config': has_config,
        'desktop_version': desktop_version(agent),
        'cli_version': cli_version(agent),
        'config_source': str(source) if has_config else '未配置',
        'provider': provider_name or '未配置',
        'protocol': protocol or '未配置',
        'selected_model': selected,
        'request_model': req_model,
        'configured_model': req_model,
        'default_model': req_model,
        'active_model': req_model,
        'observed_model': '',
        'historical_model': '',
        'catalog_name': offered.get('name') or req_model,
        'canonical_id': offered.get('canonical_id'),
        'endpoint': endpoint,
        'context_window': context,
        'context_window_source': context_source,
        'max_output_tokens': output,
        'reasoning_effort': effort,
        'thinking_mode': thinking_mode,
        'runtime_params': runtime_params,
        'runtime_active': False,
        'runtime_state': 'stopped',
        'runtime_status_text': '未运行 · 默认模型' if req_model else '未运行 · 未配置',
        'model_source': 'default' if req_model else 'none',
        'capabilities': capabilities,
        'modalities': offered.get('modalities'),
        'catalog_limits': offered.get('limit'),
        'skills': skill_info(agent),
        'captured_at': now(),
        'adapter': adapter_desc,
    }
    if with_hash and program.is_file():
        h = hashlib.sha256()
        with program.open('rb') as f:
            for block in iter(lambda: f.read(1024 * 1024), b''):
                h.update(block)
        snapshot['executable_sha256'] = h.hexdigest()
    return snapshot


def resolve_agent_model_state(config_snapshot, live_snapshot=None, active_run=None, ctx_store=None):
    """Overlay live runtime model parameters onto a default agent config snapshot.

    When the agent is actively running (via a Bench CLI run or a live host
    process/session), returns the real-time running model and every observed
    live parameter (context window/usage, max output tokens, reasoning effort,
    thinking mode, sampling/runtime parameters, TPS, PID).
    When the agent is NOT running, strictly returns the agent's real configured
    model (or empty string if unconfigured) and never invents a fake model.
    """
    base = copy.deepcopy(config_snapshot or {})
    agent = base.get('agent') or ''
    default_model = str(base.get('configured_model') or base.get('default_model') or base.get('request_model') or '').strip()
    base['configured_model'] = default_model
    base['default_model'] = default_model
    base['active_model'] = default_model
    base['request_model'] = default_model
    base['observed_model'] = ''
    base['historical_model'] = ''
    base['runtime_active'] = False
    base['runtime_state'] = 'stopped'
    base['runtime_status_text'] = '未运行 · 默认模型' if default_model else '未运行 · 未配置'
    base['model_source'] = 'default' if default_model else 'none'
    base['context_ratio'] = None
    base['last_input_tokens'] = None
    base['live_tps'] = None
    base['live_pid'] = None
    base['live_sessions'] = 0
    base['live_status'] = 'offline'
    base['live_status_text'] = '未运行'
    base['live_updated_at'] = None
    params = dict(base.get('runtime_params') or {})

    # 1) Active Bench CLI run takes highest precedence
    if (isinstance(active_run, dict) and active_run.get('agent') == agent
            and active_run.get('status') in ('preparing', 'running', 'validating')):
        reqs = [r for r in (active_run.get('requests') or []) if isinstance(r, dict)]
        last_req = reqs[-1] if reqs else {}
        run_meta = active_run.get('model') or {}
        live_model = str(
            last_req.get('response_model') or last_req.get('request_model')
            or run_meta.get('request_model') or default_model
        ).strip()
        base_endpoint = str(base.get('endpoint') or '').strip()
        run_endpoint = str(last_req.get('endpoint') or run_meta.get('endpoint') or '').strip()
        run_model_switched = bool(
            live_model and default_model and not _same_model_identity(live_model, default_model, agent)
        )
        run_ep_switched = bool(
            run_endpoint and base_endpoint
            and _canonical_endpoint_key(run_endpoint) != _canonical_endpoint_key(base_endpoint)
        )
        if run_endpoint:
            base['endpoint'] = run_endpoint
        if run_model_switched or run_ep_switched:
            base['context_window'] = None
            base['context_window_source'] = 'unknown'
            base['context_ratio'] = None
            if run_model_switched:
                base['observed_peak_input'] = None
                base['max_output_tokens'] = None
        base['runtime_active'] = True
        base['runtime_state'] = 'running'
        base['runtime_status_text'] = '运行中 · Bench 任务'
        base['model_source'] = 'live' if live_model else 'default'
        base['active_model'] = live_model or default_model
        base['request_model'] = base['active_model']
        if run_model_switched or run_ep_switched:
            run_candidates = []
            req_ctx = _parse_int_ctx(last_req.get('context_window'))
            if req_ctx:
                run_candidates.append((_CTX_SOURCE_RANK['log'], 4, req_ctx, 'log'))
            meta_model = str(run_meta.get('request_model') or '').strip()
            meta_ctx = _parse_int_ctx(run_meta.get('context_window'))
            if meta_ctx and not run_ep_switched and (not meta_model or _same_model_identity(meta_model, base['active_model'], agent)):
                meta_src = str(run_meta.get('context_window_source') or 'config').strip() or 'config'
                if meta_src != 'unknown':
                    run_candidates.append((_CTX_SOURCE_RANK.get(meta_src, 0), 3, meta_ctx, meta_src))
            if base['active_model'] and not run_ep_switched:
                offered = _catalog_entry(base['active_model'])
                if offered:
                    limits = offered.get('limit') or {}
                    if _parse_int_ctx(limits.get('context')):
                        run_candidates.append((_CTX_SOURCE_RANK['endpoint'], 2, int(limits['context']), 'endpoint'))
                    if not base.get('max_output_tokens') and limits.get('output'):
                        base['max_output_tokens'] = limits['output']
            if ctx_store is not None and base['active_model']:
                s_win, s_src, s_meta = ctx_store.resolve_stored(
                    agent, base['active_model'], endpoint_url=base.get('endpoint'), current_input=0,
                )
                if s_meta.get('peakInputTokens'):
                    base['observed_peak_input'] = int(s_meta['peakInputTokens'])
                if s_win and s_src != 'unknown':
                    run_candidates.append((_CTX_SOURCE_RANK.get(s_src, 0), 3, int(s_win), s_src))
            if run_candidates:
                run_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
                _, _, base['context_window'], base['context_window_source'] = run_candidates[0]
        if last_req.get('protocol'):
            base['protocol'] = last_req['protocol']
        max_out = last_req.get('max_completion_tokens') or last_req.get('max_tokens')
        if max_out:
            base['max_output_tokens'] = max_out
        eff = last_req.get('reasoning_effort') or (last_req.get('output_config') or {}).get('effort')
        if eff:
            base['reasoning_effort'] = eff
        if isinstance(last_req.get('thinking'), dict):
            base['thinking_mode'] = last_req['thinking'].get('type') or 'enabled'
        base['live_status'] = 'running'
        base['live_status_text'] = '任务运行中'
        base['live_sessions'] = 1
        base['runtime_params'] = params
        return base

    # 2) Live host desktop/CLI process & session snapshot
    if not isinstance(live_snapshot, dict):
        base['runtime_params'] = params
        return base
    sources = live_snapshot.get('sources') or []
    source = next((s for s in sources if isinstance(s, dict) and s.get('key') == agent), None)
    all_sessions = [a for a in (live_snapshot.get('agents') or [])
                    if isinstance(a, dict) and a.get('agent') == agent]
    running_sessions = [a for a in all_sessions if a.get('running')]
    hist_model = next(
        (str(a.get('model') or '').strip() for a in all_sessions
         if str(a.get('model') or '').strip() and str(a.get('model') or '').strip() != '—'),
        '',
    )
    base['historical_model'] = hist_model
    base['has_history'] = bool(all_sessions)
    process_running = bool(source and source.get('running'))
    if not process_running and not running_sessions:
        if ctx_store is not None and default_model:
            s_win, s_src, s_meta = ctx_store.resolve_stored(
                agent, default_model, endpoint_url=base.get('endpoint'), current_input=0,
            )
            if s_meta.get('peakInputTokens'):
                base['observed_peak_input'] = int(s_meta['peakInputTokens'])
            cur_rank = _CTX_SOURCE_RANK.get(base.get('context_window_source') or 'unknown', 0)
            if s_win and (_CTX_SOURCE_RANK.get(s_src, 0) > cur_rank or not base.get('context_window')):
                base['context_window'] = s_win
                base['context_window_source'] = s_src
        base['runtime_params'] = params
        return base

    base['runtime_active'] = True
    base['live_pid'] = (source or {}).get('main_pid') or (running_sessions[0].get('pid') if running_sessions else None)
    base['live_sessions'] = len(running_sessions)
    live_item = running_sessions[0] if running_sessions else None
    if live_item is None and process_running and all_sessions:
        # Process is running; use the active open session within the last hour
        # so an open desktop/CLI thread still reflects its real running model.
        newest = all_sessions[0]
        age = newest.get('age_seconds')
        if newest.get('running') or (isinstance(age, (int, float)) and age <= 3600):
            live_item = newest

    if live_item is not None:
        raw_model = str(live_item.get('model') or '').strip()
        has_live_model = bool(raw_model and raw_model != '—')
        live_params = live_item.get('live_params') or {}
        base['runtime_state'] = 'running'
        status_label = live_item.get('status_text') or '运行中'
        base['runtime_status_text'] = f'运行中 · {status_label}'
        base['live_status'] = live_item.get('status') or 'running'
        base['live_status_text'] = status_label
        base['live_updated_at'] = live_item.get('last_event_at')
        base['live_tps'] = (live_item.get('model_last_tps')
                            if live_item.get('model_last_tps') is not None
                            else live_item.get('model_tps'))
        base_ctx_win = _parse_int_ctx(base.get('context_window'))
        base_ctx_src = str(base.get('context_window_source') or '').strip() or (
            'config' if base_ctx_win else 'unknown'
        )
        base_endpoint = str(base.get('endpoint') or '').strip()
        live_endpoint = str(live_item.get('endpoint') or live_params.get('endpoint') or '').strip()
        model_switched = (
            has_live_model
            and bool(default_model)
            and not _same_model_identity(raw_model, default_model, agent)
        )
        endpoint_switched = (
            bool(live_endpoint)
            and bool(base_endpoint)
            and _canonical_endpoint_key(live_endpoint) != _canonical_endpoint_key(base_endpoint)
        )
        owner_changed = model_switched or endpoint_switched
        if live_endpoint:
            base['endpoint'] = live_endpoint

        # Ownership first: when the model or endpoint changed, discard the previous
        # owner's context limit and derived ratio BEFORE ranking candidate sources.
        if owner_changed:
            base['context_window'] = None
            base['context_window_source'] = 'unknown'
            base['context_ratio'] = None
            base_ctx_win = None
            base_ctx_src = 'unknown'
            if model_switched:
                base['observed_peak_input'] = None
                base['max_output_tokens'] = None

        live_ctx = _parse_int_ctx(live_item.get('context_window'))
        live_ctx_src = str(live_item.get('context_window_source') or '').strip() or (
            'reported' if live_ctx else 'unknown'
        )
        if has_live_model:
            base['model_source'] = 'live'
            base['observed_model'] = raw_model
            base['active_model'] = raw_model
            base['request_model'] = raw_model

        candidates = []
        if not owner_changed and base_ctx_win and base_ctx_src != 'unknown':
            candidates.append((_CTX_SOURCE_RANK.get(base_ctx_src, 0), 1, base_ctx_win, base_ctx_src))
        if has_live_model and not endpoint_switched:
            offered = _catalog_entry(raw_model)
            if offered:
                limits = offered.get('limit') or {}
                cat_ctx = _parse_int_ctx(limits.get('context'))
                if cat_ctx:
                    candidates.append((_CTX_SOURCE_RANK['endpoint'], 2, cat_ctx, 'endpoint'))
                if not live_params.get('max_output_tokens') and limits.get('output'):
                    base['max_output_tokens'] = limits['output']
        if live_ctx and live_ctx_src != 'unknown':
            candidates.append((_CTX_SOURCE_RANK.get(live_ctx_src, 0), 4, live_ctx, live_ctx_src))
        if ctx_store is not None and base.get('active_model'):
            s_win, s_src, s_meta = ctx_store.resolve_stored(
                agent, base['active_model'], endpoint_url=base.get('endpoint'),
                current_input=int(live_item.get('last_input_tokens') or 0),
            )
            if s_meta.get('peakInputTokens'):
                base['observed_peak_input'] = max(
                    int(base.get('observed_peak_input') or 0),
                    int(s_meta['peakInputTokens']),
                )
            if s_win and s_src != 'unknown':
                candidates.append((_CTX_SOURCE_RANK.get(s_src, 0), 3, int(s_win), s_src))

        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
            _, _, base['context_window'], base['context_window_source'] = candidates[0]
        else:
            base['context_window'] = None
            base['context_window_source'] = 'unknown'

        if live_item.get('observed_peak_input'):
            base['observed_peak_input'] = max(
                int(base.get('observed_peak_input') or 0),
                int(live_item['observed_peak_input']),
            )
        raw_input = live_item.get('last_input_tokens')
        if isinstance(raw_input, (int, float)) and not isinstance(raw_input, bool) and raw_input >= 0:
            if raw_input > 0 or 'last_input_tokens' in live_item:
                base['last_input_tokens'] = int(raw_input)
        if base.get('context_window') and int(base['context_window']) > 0:
            if (live_item.get('context_ratio') is not None
                    and live_ctx
                    and int(base['context_window']) == int(live_ctx)):
                base['context_ratio'] = float(live_item['context_ratio'])
            elif base.get('last_input_tokens') is not None and int(base['last_input_tokens']) >= 0:
                base['context_ratio'] = float(base['last_input_tokens']) / float(base['context_window'])
            else:
                base['context_ratio'] = None
        else:
            base['context_ratio'] = None
        if live_item.get('effort'):
            base['reasoning_effort'] = live_item['effort']
        if live_params.get('provider'):
            base['provider'] = live_params['provider']
        if live_params.get('protocol'):
            base['protocol'] = live_params['protocol']
        if live_params.get('max_output_tokens'):
            base['max_output_tokens'] = live_params['max_output_tokens']
        if live_params.get('thinking_mode'):
            base['thinking_mode'] = live_params['thinking_mode']
        for pkey in ('temperature', 'top_p', 'service_tier', 'approval',
                     'sandbox', 'speed', 'agent_mode', 'collaboration_mode'):
            if live_params.get(pkey) not in (None, ''):
                params[pkey] = live_params[pkey]
    else:
        base['runtime_state'] = 'idle_process'
        base['runtime_status_text'] = '进程在线 · 默认模型' if default_model else '进程在线 · 未配置'
        base['model_source'] = 'default' if default_model else 'none'
        base['live_status'] = 'idle'
        base['live_status_text'] = '进程在线'

    base['runtime_params'] = params
    return base


def refresh_catalog():
    import urllib.request
    import tls_http as _TLS
    req = urllib.request.Request('https://opencode.ai/zen/go/v1/models', headers={
        'Authorization': 'Bearer ' + credential(), 'User-Agent': 'agent-bench-desktop/1.0'})
    with _TLS.urlopen_secure(req, timeout=25, urlopen_fn=urllib.request.urlopen) as response:
        data = json.load(response)
    write_json(APP_HOME / 'data/model-catalog.json', data)
    return data


class Store:
    def __init__(self, home=APP_HOME, read_only=False):
        self.home = pathlib.Path(home)
        self.data = self.home / 'data'
        self.db = self.data / 'bench.sqlite3'
        self.read_only = bool(read_only)
        if self.read_only:
            if not self.db.exists():
                raise RuntimeError('只读快照不存在：' + str(self.db))
            return
        self.data.mkdir(parents=True, exist_ok=True)
        with self.connect() as c:
            c.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created TEXT, agent TEXT, status TEXT, payload TEXT)')
            # Additive, rollback-safe projection for fast summary/history reads.
            # The authoritative record remains the run payload in ``runs``.
            c.execute('CREATE TABLE IF NOT EXISTS monitor_summaries ('
                      'run_id TEXT PRIMARY KEY, created TEXT, agent TEXT, '
                      'status TEXT, ended TEXT, payload TEXT)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_monitor_summaries_ended '
                      'ON monitor_summaries(ended DESC)')

    @contextlib.contextmanager
    def connect(self):
        if self.read_only:
            c = sqlite3.connect('file:' + self.db.as_posix() + '?mode=ro', uri=True, timeout=20)
        else:
            c = sqlite3.connect(self.db, timeout=20)
            c.execute('PRAGMA journal_mode=WAL')
        try:
            with c:
                yield c
        finally:
            c.close()

    def save(self, run):
        if self.read_only:
            raise RuntimeError('历史快照为只读，不能写入。')
        with self.connect() as c:
            c.execute('INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?)',
                      (run['id'], run['created_at'], run['agent'], run['status'], json.dumps(run, ensure_ascii=False)))
        write_json(self.home / 'data/runs' / run['id'] / 'result.json', run)
        self.save_monitor_summary(run)

    def save_monitor_summary(self, run):
        """Project a completed monitor summary; never required for a run to succeed."""
        summary = run.get('monitor')
        if self.read_only or not isinstance(summary, dict):
            return
        try:
            with self.connect() as c:
                c.execute('INSERT OR REPLACE INTO monitor_summaries VALUES (?,?,?,?,?,?)',
                          (run['id'], run.get('created_at'), run.get('agent'),
                           run.get('status'), run.get('ended_at') or summary.get('ended_at'),
                           json.dumps(summary, ensure_ascii=False)))
        except (OSError, ValueError, sqlite3.Error):
            # Monitoring is passive; a projection failure must not fail the run.
            pass

    def monitor_summaries(self, limit=800):
        if not self.db.exists():
            return []
        try:
            with contextlib.closing(sqlite3.connect(
                    'file:' + self.db.as_posix() + '?mode=ro', uri=True, timeout=20)) as c:
                rows = c.execute('SELECT payload FROM monitor_summaries '
                                 'ORDER BY COALESCE(ended, created) DESC LIMIT ?',
                                 (int(limit),)).fetchall()
            return [json.loads(row[0]) for row in rows]
        except (OSError, ValueError, sqlite3.Error):
            return []

    def monitor_summary(self, run_id):
        if not self.db.exists() or not run_id:
            return None
        try:
            with contextlib.closing(sqlite3.connect(
                    'file:' + self.db.as_posix() + '?mode=ro', uri=True, timeout=20)) as c:
                row = c.execute('SELECT payload FROM monitor_summaries WHERE run_id=?',
                                (run_id,)).fetchone()
            return json.loads(row[0]) if row else None
        except (OSError, ValueError, sqlite3.Error):
            return None

    def list(self):
        with self.connect() as c:
            return [json.loads(row[0]) for row in c.execute('SELECT payload FROM runs ORDER BY created DESC, rowid DESC')]

    def list_snapshot(self):
        """Read history through a read-only URI.  Never writes old records."""
        if not self.db.exists():
            return []
        with contextlib.closing(sqlite3.connect('file:' + self.db.as_posix() + '?mode=ro', uri=True, timeout=20)) as c:
            return [json.loads(row[0]) for row in c.execute('SELECT payload FROM runs ORDER BY created DESC, rowid DESC')]

    def recover(self):
        if self.read_only:
            return
        for run in self.list():
            if run['status'] in ('queued', 'preparing', 'running', 'validating'):
                run.update(status='interrupted', error='应用上次退出时运行尚未完成；未自动重跑。', ended_at=now())
                if isinstance(run.get('monitor'), dict):
                    run['monitor']['status'] = 'interrupted'
                    run['monitor']['live'] = False
                self.save(run)

    def export_json(self, path, runs=None):
        write_json(path, {'application': 'Agent Bench', 'exported_at': now(), 'runs': self.list() if runs is None else runs})

    def export_csv(self, path, runs=None):
        fields = ['id', 'batch_id', 'task_name', 'agent', 'status', 'grade', 'repeat', 'created_at',
                  'benchmark_suite', 'benchmark_split', 'benchmark_task_id', 'benchmark_condition', 'benchmark_success',
                  'benchmark_attacker_success', 'helper_total_tokens',
                  'study_id', 'panel_id', 'experiment_phase', 'experiment_stratum', 'replicate', 'manifest_sha256',
                  'elapsed_seconds', 'ttft_seconds', 'api_seconds', 'input_tokens', 'output_tokens',
                  'reasoning_tokens', 'cache_read_tokens', 'cache_write_tokens', 'total_tokens',
                  'usage_source', 'usage_complete', 'model', 'response_models', 'cli_version', 'provider',
                  'protocol', 'upstream_endpoint', 'context_window', 'max_output_tokens', 'reasoning_effort',
                  'executable', 'executable_sha256', 'request_count', 'error']
        with pathlib.Path(path).open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for run in self.list() if runs is None else runs:
                meta = run.get('model', {})
                flat = {**run, **run.get('metrics', {}), **meta, 'model': meta.get('request_model'),
                        'response_models': ';'.join(sorted({r['response_model'] for r in run.get('requests', []) if r.get('response_model')})),
                        'upstream_endpoint': meta.get('endpoint') or (run.get('transport') or {}).get('upstream_endpoint')}
                benchmark = run.get('benchmark', {})
                experiment = benchmark.get('experiment', {})
                flat.update(study_id=experiment.get('study_id'), panel_id=experiment.get('panel_id'),
                            experiment_phase=experiment.get('phase'), experiment_stratum=experiment.get('stratum'),
                            replicate=experiment.get('replicate'), manifest_sha256=experiment.get('manifest_sha256'))
                flat.update(benchmark_suite=benchmark.get('suite'), benchmark_split=benchmark.get('split'),
                            benchmark_task_id=benchmark.get('task_id'), benchmark_condition=benchmark.get('condition'),
                            benchmark_success=run.get('benchmark_score', {}).get('success'),
                            benchmark_attacker_success=run.get('benchmark_score', {}).get('attacker_success'),
                            helper_total_tokens=run.get('helper_usage', {}).get('metrics', {}).get('total_tokens'))
                writer.writerow({k: flat.get(k) for k in fields})


def normalize_usage(usage):
    """Delegate token normalization to runtime_monitor to prevent dual-parser drift."""
    normalized = RM.normalize_usage(usage)
    if normalized is None:
        return None
    return {key: normalized.get(key) for key in (
        'input_tokens', 'output_tokens', 'total_tokens',
        'reasoning_tokens', 'cache_read_tokens', 'cache_write_tokens')}


def aggregate_requests(records, started):
    observed = [normalize_usage(r.get('usage')) for r in records]
    good = [x for x in observed if x is not None]
    metrics = {'request_count': len(records), 'usage_source': 'upstream' if good else 'not_reported',
               'usage_complete': bool(records) and len(good) == len(records),
               'api_seconds': round(sum(r.get('duration_seconds', 0) for r in records), 3),
               'ttft_seconds': None}
    for field in ('input_tokens', 'output_tokens', 'total_tokens', 'reasoning_tokens', 'cache_read_tokens', 'cache_write_tokens'):
        values = [x[field] for x in good if x.get(field) is not None]
        metrics[field] = sum(values) if values else None
    first = [r['first_token_at'] for r in records if r.get('first_token_at') is not None]
    if first:
        metrics['ttft_seconds'] = round(min(first) - started, 3)
    return metrics


def aggregate_costs(records):
    """Sum only cost fields the upstream actually reported.

    Direct charges and subscription allowance stay in separate ledgers and are
    never added together.  An amount without a currency/source stays unknown
    instead of being assumed to be USD.  ``list_cost`` is a catalogue
    reference, never an actual bill.
    """
    direct = collections.defaultdict(float)
    allowance = collections.defaultdict(float)
    list_total = 0.0
    requests = cost_fields = allowance_fields = unknown_currency = 0
    sources = set()
    for record in records or []:
        usage = record.get('usage') or {}
        if not isinstance(usage, dict):
            continue
        opencode = usage.get('opencode') or {}
        requests += 1
        currency = str(usage.get('currency') or '').strip().upper()
        if not currency and opencode.get('billing_source'):
            currency = 'USD'
        cost = usage.get('cost')
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            if currency:
                direct[currency] += float(cost)
                cost_fields += 1
                billing = str(opencode.get('billing_source') or '')
                sources.add(('opencode ' + billing).strip() if billing else '服务端 cost')
            else:
                unknown_currency += 1
                sources.add('服务端 cost（币种缺失）')
        value = opencode.get('allowance')
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if currency:
                allowance[currency] += float(value)
                allowance_fields += 1
                sources.add('opencode allowance')
            else:
                unknown_currency += 1
                sources.add('opencode allowance（币种缺失）')
        list_value = opencode.get('list_cost')
        if isinstance(list_value, (int, float)) and not isinstance(list_value, bool):
            list_total += float(list_value)
    return {
        'direct': dict(direct), 'allowance': dict(allowance),
        'list_cost': list_total, 'requests': requests,
        'cost_fields': cost_fields, 'allowance_fields': allowance_fields,
        'unknown_currency': unknown_currency, 'sources': sorted(sources),
    }


def count_input_images(content):
    """Count native image blocks, including images nested inside MCP tool results."""
    if isinstance(content, list):
        return sum(count_input_images(part) for part in content)
    if isinstance(content, dict):
        return int(content.get('type') in ('image_url', 'input_image', 'image')) + count_input_images(content.get('content'))
    return 0


class UsageRelay:
    def __init__(self, key, session, agent, emit=lambda *_: None, expected_model=None):
        self.key, self.session, self.agent, self.emit = key, session, agent, emit
        self.expected_model = str(expected_model or '').strip() or None
        self.token = uuid.uuid4().hex
        self.records = []
        self.lock = threading.Lock()
        self.connections = set()
        self.inflight = set()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.0'

            def log_message(self, *_):
                pass

            def do_POST(self):
                if (self.headers.get('Authorization') != 'Bearer ' + owner.token
                        and self.headers.get('x-api-key') != owner.token):
                    self.send_error(403); return
                path = self.path.split('?', 1)[0].rstrip('/')
                anthropic = owner.agent == 'claude' and path == '/v1/messages'
                if path != '/v1/chat/completions' and not anthropic:
                    self.send_error(404); return
                count = int(self.headers.get('Content-Length', '0'))
                if count > 64 * 1024 * 1024:
                    self.send_error(413); return
                body = self.rfile.read(count)
                begin = time.perf_counter()
                record = {'id': uuid.uuid4().hex, 'started_at': now(), 'usage': None,
                          'begin_perf': begin, 'first_token_at': None,
                          'first_content_at': None,
                          'response_model': None, 'response_id': None,
                          'stream_char_total': 0, 'stream_content_chars': 0,
                          'stream_thinking_chars': 0, 'stream_tool_chars': 0,
                          'stream_events': 0, 'tool_call_ids': []}
                done = threading.Event()
                conn = None
                with owner.lock:
                    owner.records.append(record)
                    owner.inflight.add(done)
                try:
                    payload = json.loads(body)
                    # Content-free image transport evidence; never retain image payloads here.
                    record['input_image_blocks'] = count_input_images(payload.get('messages', []))
                    record.update(request_model=payload.get('model'), max_tokens=payload.get('max_tokens'),
                                  max_completion_tokens=payload.get('max_completion_tokens'),
                                  reasoning_effort=payload.get('reasoning_effort'), thinking=payload.get('thinking'),
                                  output_config=payload.get('output_config'),
                                  protocol='Anthropic Messages' if anthropic else 'OpenAI Chat Completions',
                                  tools_count=len(payload.get('tools', [])))
                    if owner.expected_model and payload.get('model') != owner.expected_model:
                        raise ValueError('模型与当前配置模型不一致，已停止转发：' + str(payload.get('model')))
                    if payload.get('stream') and not anthropic:
                        payload.setdefault('stream_options', {})['include_usage'] = True
                        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                        record['usage_collection'] = 'stream_options.include_usage=true'
                    owner.emit('request', record['request_model'])
                    conn = http.client.HTTPSConnection('opencode.ai', timeout=300)
                    with owner.lock: owner.connections.add(conn)
                    headers = {
                        'Authorization': 'Bearer ' + owner.key, 'Content-Type': 'application/json',
                        'Accept': 'text/event-stream, application/json', 'Accept-Encoding': 'identity',
                        'User-Agent': 'agent-bench-desktop/1.0 (' + owner.agent + ')',
                        'x-opencode-session': owner.session, 'x-opencode-client': owner.agent}
                    if anthropic:
                        headers['anthropic-version'] = self.headers.get('anthropic-version', '2023-06-01')
                        if self.headers.get('anthropic-beta'):
                            headers['anthropic-beta'] = self.headers['anthropic-beta']
                    conn.request('POST', '/inference/go/anthropic/v1/messages' if anthropic else '/zen/go/v1/chat/completions',
                                 body=body, headers=headers)
                    upstream = conn.getresponse()
                    record['http_status'] = upstream.status
                    ctype = upstream.getheader('Content-Type', 'application/json')
                    record['response_streamed'] = 'event-stream' in ctype
                    self.send_response(upstream.status)
                    self.send_header('Content-Type', ctype)
                    self.send_header('Connection', 'close')
                    for name in ('retry-after',):
                        value = upstream.getheader(name)
                        if value: self.send_header(name, value)
                    self.end_headers()
                    pending, plain = b'', bytearray()

                    def observe(obj):
                        if not isinstance(obj, dict): return
                        message = obj.get('message') if isinstance(obj.get('message'), dict) else obj
                        usage = message.get('usage')

                        def add_stream(kind, value):
                            if not isinstance(value, str) or not value:
                                return
                            record['stream_char_total'] += len(value)
                            record['stream_events'] += 1
                            key = 'stream_' + kind + '_chars'
                            record[key] = record.get(key, 0) + len(value)
                            now_perf = time.perf_counter()
                            if record['first_token_at'] is None:
                                record['first_token_at'] = now_perf
                            if kind != 'thinking' and record['first_content_at'] is None:
                                record['first_content_at'] = now_perf

                        def add_tool_id(ident):
                            if ident is None:
                                return
                            ident = str(ident)
                            if ident and ident not in record['tool_call_ids']:
                                record['tool_call_ids'].append(ident)
                            now_perf = time.perf_counter()
                            if record['first_token_at'] is None:
                                record['first_token_at'] = now_perf
                            if record['first_content_at'] is None:
                                record['first_content_at'] = now_perf

                        if anthropic:
                            if isinstance(usage, dict):
                                record['usage'] = {**(record.get('usage') or {}), **usage}
                            if message.get('model'): record['response_model'] = message['model']
                            if message.get('id'): record['response_id'] = message['id']
                            kind = obj.get('type')
                            if kind == 'content_block_start':
                                block = obj.get('content_block') or {}
                                if block.get('type') == 'tool_use':
                                    add_tool_id(block.get('id'))
                            elif kind == 'content_block_delta':
                                delta = obj.get('delta') or {}
                                dtype = delta.get('type')
                                if dtype == 'text_delta':
                                    add_stream('content', delta.get('text'))
                                elif dtype == 'thinking_delta':
                                    add_stream('thinking', delta.get('thinking'))
                                elif dtype == 'input_json_delta':
                                    add_stream('tool', delta.get('partial_json'))
                        else:
                            if isinstance(usage, dict): record['usage'] = usage
                            if obj.get('model'): record['response_model'] = obj['model']
                            if obj.get('id'): record['response_id'] = obj['id']
                            for choice in obj.get('choices', []):
                                delta = choice.get('delta') or {}
                                add_stream('content', delta.get('content'))
                                add_stream('thinking', delta.get('reasoning_content')
                                           or delta.get('reasoning'))
                                for call in delta.get('tool_calls') or []:
                                    add_tool_id(call.get('id'))
                                    add_stream('tool', (call.get('function') or {}).get('arguments'))
                                message = choice.get('message') or {}
                                add_stream('content', message.get('content'))
                                for call in message.get('tool_calls') or []:
                                    add_tool_id(call.get('id'))
                                    add_stream('tool', (call.get('function') or {}).get('arguments'))
                    while True:
                        block = upstream.read1(8192)
                        if not block: break
                        self.wfile.write(block); self.wfile.flush()
                        if 'event-stream' in ctype:
                            pending += block
                            while b'\n' in pending:
                                line, pending = pending.split(b'\n', 1)
                                if line.startswith(b'data:'):
                                    try: observe(json.loads(line[5:].strip()))
                                    except ValueError: pass
                        elif len(plain) < 4 * 1024 * 1024:
                            plain.extend(block)
                    if plain:
                        try: observe(json.loads(plain))
                        except ValueError: pass
                    conn.close()
                except Exception as error:
                    record['error'] = redact(str(error), (owner.key, owner.token))
                    try:
                        self.send_error(502, 'Upstream request failed')
                    except OSError: pass
                finally:
                    record['duration_seconds'] = round(time.perf_counter() - begin, 3)
                    record['ended_at_perf'] = time.perf_counter()
                    record['tool_call_ids'] = list(record.get('tool_call_ids') or [])
                    if conn:
                        conn.close()
                    with owner.lock:
                        owner.connections.discard(conn)
                        owner.inflight.discard(done)
                    done.set()
                    owner.emit('usage', normalize_usage(record.get('usage')))

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.base = f'http://127.0.0.1:{self.server.server_port}/v1'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def snapshot(self):
        """Thread-safe observation of relay records.  Reading this never changes
        a request body, prompt, tool list or request timing."""
        with self.lock:
            return {'records': copy.deepcopy(self.records), 'in_flight': len(self.inflight)}

    def telemetry_records(self):
        """Shallow copy of the fields the live gauges need.

        The relay lock is held only while copying references, so a 4 Hz UI
        sample never blocks the upstream stream for a deep copy of every
        historical request.
        """
        fields = ('id', 'started_at', 'usage', 'duration_seconds', 'begin_perf',
                  'response_streamed',
                  'first_token_at', 'first_content_at', 'ended_at_perf', 'error',
                  'http_status', 'request_model', 'response_model',
                  'stream_char_total', 'stream_content_chars',
                  'stream_thinking_chars', 'stream_tool_chars', 'stream_events',
                  'tool_call_ids')
        with self.lock:
            return [{key: record.get(key) for key in fields} for record in self.records]

    def inflight_count(self):
        with self.lock:
            return len(self.inflight)

    def close(self):
        with self.lock:
            connections, inflight = list(self.connections), list(self.inflight)
        for conn in connections:
            try:
                sock = getattr(conn, 'sock', None)
                if sock: sock.shutdown(socket.SHUT_RDWR)
                conn.close()
            except OSError: pass
        self.server.shutdown()
        self.server.server_close()
        deadline = time.monotonic() + 2
        for done in inflight: done.wait(max(0, deadline - time.monotonic()))


def link_directory(source, destination):
    if not source.is_dir() or destination.exists(): return
    if os.name == 'nt':
        result = short_process(['cmd', '/c', 'mklink', '/J', str(destination), str(source)], timeout=15)
        if result.returncode: raise RuntimeError('无法创建全局资源目录连接：' + str(source))
    else:
        destination.symlink_to(source, target_is_directory=True)


def prepare_config(agent, folder, relay, isolated=False, model_info=None):
    _, home = paths(agent)
    folder.mkdir(parents=True, exist_ok=True)
    settings = read_json(home / 'settings.json', {})
    snap = model_info if isinstance(model_info, dict) else model_snapshot(agent, with_hash=False)
    target_model = str(snap.get('request_model') or '').strip() or MODEL
    target_ctx = _parse_int_ctx(snap.get('context_window'))
    target_out = _parse_int_ctx(snap.get('max_output_tokens'))
    target_effort = str(snap.get('reasoning_effort') or '').strip() or None
    if not isolated:
        for filename in ('CLAUDE.md', 'CODEBUDDY.md', 'AGENTS.md', 'SYSTEM.md', 'APPEND_SYSTEM.md'):
            if (home / filename).exists(): shutil.copy2(home / filename, folder / filename)
        for dirname in ('skills', 'plugins', 'agents', 'commands', 'extensions', 'prompts', 'themes'):
            link_directory(home / dirname, folder / dirname)
    else:
        settings = {k: settings[k] for k in ('model', 'providers', 'defaultThinkingLevel') if k in settings}
    for key in ('maxTurns', 'max_turns', 'maxSteps', 'max_steps'):
        settings.pop(key, None)
    if agent == 'claude':
        # A run-local config uses a disposable relay token, never the upstream credential,
        # while preserving the user's real configured model, context, output and effort settings.
        env_map = dict(settings.get('env') or {})
        env_map.update({
            'ANTHROPIC_BASE_URL': relay.base.removesuffix('/v1'),
            'ANTHROPIC_AUTH_TOKEN': relay.token,
            'ANTHROPIC_MODEL': target_model,
            'NO_PROXY': 'localhost,127.0.0.1,opencode.ai',
            'no_proxy': 'localhost,127.0.0.1,opencode.ai',
        })
        if target_ctx:
            env_map['CLAUDE_CODE_MAX_CONTEXT_TOKENS'] = str(target_ctx)
        if target_out:
            env_map['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] = str(target_out)
        if target_effort:
            env_map['CLAUDE_CODE_EFFORT_LEVEL'] = target_effort
        settings['env'] = env_map
        settings['model'] = target_model
        if target_effort:
            settings['effortLevel'] = target_effort
    elif agent == 'codebuddy':
        data = read_json(home / 'models.json', {})
        models = data.get('models', []) if isinstance(data, dict) else data
        model = copy.deepcopy(_pick_custom_model_list(models, target_model))
        if not model:
            raise RuntimeError('未找到可用的 CodeBuddy 模型配置，请先检查 models.json。')
        chosen_id = str(model.get('id') or target_model).strip()
        model.update(url=relay.base + '/chat/completions', apiKey=relay.token)
        settings['model'] = 'custom-local:' + chosen_id
        if target_effort:
            settings['reasoningEffort'] = target_effort
        if target_ctx:
            settings['autoCompactWindow'] = target_ctx
        write_json(folder / 'models.json', {'models': [model], 'availableModels': [chosen_id]})
    elif agent == 'pi':
        data = read_json(home / 'models.json', {})
        providers = data.get('providers') or {}
        prov_key = str(settings.get('defaultProvider') or ('opencode-go' if 'opencode-go' in providers else next(iter(providers), '')))
        provider = copy.deepcopy(providers[prov_key])
        provider.update(baseUrl=relay.base, apiKey=relay.token)
        write_json(folder / 'models.json', {'providers': {prov_key: provider}})
        write_json(folder / 'auth.json', {prov_key: {'type': 'api_key', 'key': relay.token}})
    else:
        providers = settings.get('providers') or {}
        prov_key = 'opencode-go' if 'opencode-go' in providers else next(iter(providers), '')
        provider = copy.deepcopy(providers[prov_key])
        provider.update(baseUrl=relay.base, apiKey=relay.token)
        write_json(folder / 'provider.json', {'providers': {prov_key: provider}, 'model': settings['model']})
        return
    write_json(folder / 'settings.json', settings)


def command_for(agent, config, prompt_path, session, no_tools):
    from agent_discovery.models import InvocationError
    primary_ch = 'desktop' if agent in _DESKTOP_RUNTIME_AGENTS else 'cli'
    inv = resolve_agent_invocation(agent, primary_ch, purpose='run', require_current_validation=True)
    inst = _unified_installation(agent)
    if inv.manual_override or inst is not None:
        if inv.failure_code or not inv.target:
            raise InvocationError(
                inv.failure_message or f'{agent} 的 {primary_ch.upper()} 路径不可用，请重新配置或检测。',
                failure_code=inv.failure_code or 'CLI_NOT_DISCOVERED',
            )
        program = pathlib.Path(inv.target)
    else:
        program, _ = paths(agent)
        if not str(program) or inv.failure_code == 'DISCOVERY_SOURCE_DISABLED':
            raise InvocationError(
                inv.failure_message or f'{agent} 的 {primary_ch.upper()} 路径不可用。',
                failure_code=inv.failure_code or 'CLI_NOT_DISCOVERED',
            )
    env = os.environ.copy()
    for key in ('ACC_PRODUCT_CONFIG_PATH', 'WORKBUDDY_CONFIG_DIR', 'CODEBUDDY_FORCE_LITE_WB_BUNDLE',
                'ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'PI_CODING_AGENT_DIR'):
        env.pop(key, None)
    prompt = prompt_path.read_text('utf-8')
    if agent == 'claude':
        # Keep inherited provider/auth switches from overriding the isolated snapshot.
        for key in list(env):
            if key.startswith(('ANTHROPIC_', 'CLAUDE_CODE_')) or key in ('CLAUDE_CONFIG_DIR', 'CLAUDECODE'):
                env.pop(key, None)
        cfg_settings = read_json(pathlib.Path(config) / 'settings.json', {})
        cfg_env = cfg_settings.get('env') if isinstance(cfg_settings.get('env'), dict) else {}
        env.update(cfg_env)
        env['CLAUDE_CONFIG_DIR'] = str(config)
        run_model = str(cfg_settings.get('model') or cfg_env.get('ANTHROPIC_MODEL') or '').strip()
        run_effort = str(cfg_settings.get('effortLevel') or cfg_env.get('CLAUDE_CODE_EFFORT_LEVEL') or '').strip()
        run_ctx = _parse_int_ctx(cfg_env.get('CLAUDE_CODE_MAX_CONTEXT_TOKENS') or cfg_settings.get('autoCompactWindow'))
        args = [str(program), '-p', prompt]
        if run_model:
            args += ['--model', run_model]
        if run_effort:
            args += ['--effort', run_effort]
        if run_ctx:
            args += ['--autocompact', str(run_ctx)]
        args += ['--session-id', session,
                 '--settings', str(pathlib.Path(config) / 'settings.json'), '--setting-sources', '',
                 '--permission-mode', 'auto', '--output-format', 'stream-json', '--verbose']
        if no_tools: args += ['--tools', '']
    elif agent == 'codebuddy':
        cfg_settings = read_json(pathlib.Path(config) / 'settings.json', {})
        run_model = str(cfg_settings.get('model') or '').strip()
        run_effort = str(cfg_settings.get('reasoningEffort') or '').strip()
        run_ctx = _parse_int_ctx(cfg_settings.get('autoCompactWindow'))
        env['CODEBUDDY_CONFIG_DIR'] = str(config)
        if run_model:
            env['CODEBUDDY_SMALL_FAST_MODEL'] = run_model
            env['CODEBUDDY_BIG_SLOW_MODEL'] = run_model
        args = [str(program), '-p', prompt]
        if run_model:
            args += ['--model', run_model]
        if run_effort:
            args += ['--effort', run_effort]
        if run_ctx:
            args += ['--autocompact', str(run_ctx)]
        args += ['--session-id', session, '--permission-mode', 'auto',
                 '--output-format', 'stream-json', '--verbose', '-H', 'x-opencode-session:' + session]
        if no_tools: args += ['--tools', '']
    elif agent == 'qoder':
        env['ELECTRON_RUN_AS_NODE'] = '1'
        env['AGENT_BENCH_NODE_EXE'] = os.getenv('AGENT_BENCH_NODE_EXE') or shutil.which('node') or ''
        if not pathlib.Path(env['AGENT_BENCH_NODE_EXE']).is_file():
            raise FileNotFoundError('Qoder 运行需要 Node.js，请设置 AGENT_BENCH_NODE_EXE')
        args = [str(program), str(pathlib.Path(__file__).with_name('qoder_runner.mjs')), str(prompt_path), str(config / 'provider.json'), session, str(no_tools).lower()]
    elif _generic_agent_spec(agent) is not None:
        spec = _generic_agent_spec(agent)
        exe = (
            program
            if (inv.manual_override or (str(program) and program.is_file()))
            else (spec.cli_exe if (spec.cli_exe and spec.cli_exe.is_file()) else program)
        )
        for k, v in spec.extra_env:
            env[k] = v
        template = list(spec.run_args) if spec.run_args else ([] if spec.stdin_prompt else ['-p', '{prompt}'])
        args = [str(exe)]
        for tok in template:
            args.append(tok.replace('{prompt}', prompt).replace('{prompt_file}', str(prompt_path)).replace('{session}', session))
        if no_tools and spec.no_tools_args:
            args.extend(spec.no_tools_args)
    else:
        env.update(ELECTRON_RUN_AS_NODE='1', PI_CODING_AGENT_DIR=str(config))
        args = [str(program), str(pi_cli_bundle(program)),
                '--provider', 'opencode-go', '--model', MODEL, '--thinking', 'max', '--session-id', session,
                '--mode', 'json', '-p']
        if no_tools: args += ['--no-tools']
    return args, env


class NativeEvents:
    def __init__(self, agent):
        self.agent, self.completed, self.error = agent, False, None
        self.observed_model, self.native_usage, self.result = None, None, ''
        self.api_ms, self.turns, self.tool_calls = None, None, 0
        self.init_metadata = {}
        self.observer = ObservationCollector(agent)
        self.observation_errors = 0

    def consume(self, event):
        typ = event.get('type')
        # Observation is read-only and independent from completion/scoring.
        try:
            self.observer.consume(event)
            self.tool_calls = self.observer.tool_call_count
            if self.agent == 'pi' and self.observer.turn_count is not None:
                self.turns = self.observer.turn_count
        except Exception:
            # Measurement must never turn a native successful result into a
            # failed evaluation. Incomplete observations remain unavailable.
            self.observation_errors += 1
        if typ == 'system' and event.get('subtype') == 'init':
            self.observed_model = event.get('model')
            self.init_metadata = {k: event.get(k) for k in ('model', 'qodercli_version', 'protocol_version',
                                  'permissionMode', 'tools', 'skills', 'plugins') if k in event}
        if typ in ('tool_execution_start', 'tool_use'):
            self.tool_calls = self.observer.tool_call_count
        if typ == 'result':
            self.completed = True
            self.native_usage = event.get('usage')
            api_ms, turns = event.get('duration_api_ms'), event.get('num_turns')
            if api_ms is not None:
                self.api_ms = api_ms
            if isinstance(turns, (int, float)) and not (self.agent == 'pi' and self.turns is not None):
                self.turns = turns
            self.result = event.get('result') or self.result
            if event.get('is_error') or event.get('subtype') != 'success':
                self.error = str(event.get('result') or event.get('subtype') or event.get('errors'))
        if typ == 'message_end' and event.get('message', {}).get('role') == 'assistant':
            msg = event['message']
            self.observed_model = str(msg.get('provider', '')) + '/' + str(msg.get('model', ''))
            self.native_usage = msg.get('usage')
            text = ''.join(p.get('text', '') for p in msg.get('content', []) if p.get('type') == 'text')
            if text: self.result = text
            if msg.get('stopReason') in ('error', 'aborted'): self.error = msg.get('errorMessage', msg['stopReason'])
        if typ == 'agent_end': self.completed = True

    def observations(self):
        snapshot = self.observer.snapshot()
        if self.observation_errors:
            snapshot.update(available=False, observation_errors=self.observation_errors)
        return snapshot

def stop_process(process):
    if process.poll() is not None: return
    if os.name == 'nt': short_process(['taskkill', '/PID', str(process.pid), '/T', '/F'], timeout=15)
    else: process.kill()


class Runner:
    def __init__(self, store, emit=lambda *_: None):
        self.store, self.emit = store, emit
        self.cancelled = threading.Event()
        self.thread = None
        self._live_lock = threading.Lock()
        self._live_relay = None
        self._live_run_id = None
        self._live_started = None
        self.monitor = RM.MonitorService(store)
        self._monitor_run_id = None

    @property
    def active(self):
        return bool(self.thread and self.thread.is_alive())

    def cancel(self): self.cancelled.set()

    def _register_relay(self, run_id, relay, started):
        with self._live_lock:
            self._live_relay, self._live_run_id, self._live_started = relay, run_id, started

    def _unregister_relay(self, run_id):
        with self._live_lock:
            if self._live_run_id == run_id:
                self._live_relay = self._live_run_id = self._live_started = None

    def _begin_monitor(self, run, begin, folder):
        self._monitor_run_id = run.get('id')
        return self.monitor.begin(
            run, begin, journal_path=pathlib.Path(folder) / 'monitor-events.jsonl')

    def _relay_emit(self, run_id, typ, value):
        if typ == 'request':
            try:
                # Journal the real request boundary for the task timeline.
                self.monitor.note_model_request(time.perf_counter())
            except Exception:
                pass
        elif typ == 'usage':
            try:
                self.monitor.note_model_response(time.perf_counter())
            except Exception:
                pass
        self.emit(typ, {'run_id': run_id, 'value': value})

    def live_snapshot(self, run_id=None):
        """Read-only live sample for the monitor page.

        The relay snapshot is copied under its own lock; the monitor never
        touches the request body, prompt, tool list or timing.
        """
        with self._live_lock:
            relay, active_id = self._live_relay, self._live_run_id
        if relay is None or self.monitor.live is None:
            return None
        if run_id and active_id != run_id:
            return None
        try:
            records = relay.telemetry_records()
            return self.monitor.sample(
                records, time.perf_counter(), status='running', runner_active=True)
        except Exception:
            # A monitor sample failure must never affect the running agent.
            return None

    def submit(self, spec):
        if self.active: raise RuntimeError('已有评测正在运行。')
        spec = copy.deepcopy(spec)
        if not spec.get('prompt', '').strip(): raise ValueError('请填写任务提示词。')
        if not spec.get('agents'): raise ValueError('请选择至少一个 CLI。')
        for agent in spec['agents']:
            if not is_known_agent(agent): raise ValueError('未知 CLI。')
        spec['repeats'] = max(1, min(20, int(spec.get('repeats', 1))))
        apply_execution_policy(spec)
        source = spec.get('source', '').strip()
        if source:
            source = pathlib.Path(source).resolve()
            if not source.is_dir(): raise ValueError('工作目录不存在。')
            if self.store.home.resolve().is_relative_to(source):
                raise ValueError('工作目录不能包含本应用及结果目录，以免递归复制。')
            spec['source'] = str(source)
        if any(a in _RELAY_AGENTS for a in spec['agents']):
            credential()
        batch = uuid.uuid4().hex[:12]
        jobs = []
        for repeat in range(1, spec['repeats'] + 1):
            for agent in spec['agents']:
                run = {'id': str(uuid.uuid4()), 'batch_id': batch, 'task_name': spec.get('task_name') or '未命名评测',
                       'agent': agent, 'repeat': repeat, 'created_at': now(), 'status': 'queued',
                       'grade': 'ungraded', 'spec': spec, 'metrics': {}}
                self.store.save(run); jobs.append(run)
        self.cancelled.clear()
        self.thread = threading.Thread(target=self._batch, args=(jobs,), daemon=True)
        self.thread.start()
        return batch

    def _batch(self, jobs):
        try:
            for run in jobs:
                if self.cancelled.is_set():
                    run.update(status='cancelled', ended_at=now()); self.store.save(run); continue
                self._one(run)
        finally: self.emit('batch_done', None)

    def _one(self, run):
        folder = self.store.home / 'data/runs' / run['id']
        workspace, config = folder / 'workspace', folder / 'runtime'
        folder.mkdir(parents=True, exist_ok=True)
        relay, process = None, None
        spec, agent = run['spec'], run['agent']
        if spec.get('benchmark'):
            run.update(status='failed', error='Benchmark 评测入口已停用；请使用运行任务。',
                       ended_at=now())
            self.store.save(run); self.emit('run_done', run)
            return
        parser = NativeEvents(agent)
        begin = None
        cancelled_noted = False
        apply_execution_policy(spec)
        try:
            if not run.get('preparing_at'):
                run['preparing_at'] = now()
            run['status'] = 'preparing'; self.store.save(run); self.emit('run', run)
            generic_spec = _generic_agent_spec(agent)
            run['model'] = model_snapshot(agent)
            if not run['model']['installed']: raise RuntimeError('未找到 CLI 可执行文件。')
            if spec.get('source'):
                shutil.copytree(spec['source'], workspace)
            else: workspace.mkdir()
            if self.cancelled.is_set():
                run['status'] = 'cancelled'; return
            prompt_file = folder / 'prompt.txt'
            prompt_file.write_text(spec['prompt'], encoding='utf-8')
            secrets = ()
            if generic_spec is None:
                key = credential()
                expected_model = str(run['model'].get('request_model') or '').strip() or None
                relay = UsageRelay(key, run['id'], agent,
                                   lambda typ, value: self._relay_emit(run['id'], typ, value),
                                   expected_model=expected_model)
                secrets = (key, relay.token)
                run['transport'] = {'local_endpoint': relay.base, 'upstream_endpoint': CLAUDE_UPSTREAM if agent == 'claude' else UPSTREAM,
                                    'request_adjustment': 'none' if agent == 'claude' else 'stream_options.include_usage=true',
                                    'note': '原生 Anthropic Messages 流及 usage。' if agent == 'claude' else '生成参数不变；仅要求服务端在流中返回 usage。'}
                prepare_config(agent, config, relay, model_info=run['model'])
            else:
                config.mkdir(parents=True, exist_ok=True)
                run['transport'] = {'mode': 'generic_cli', 'source': generic_spec.source,
                                    'output_format': generic_spec.output_format,
                                    'note': '通用本地 CLI 直接执行（保留其自身配置与凭据）。'}
            args, env = command_for(agent, config, prompt_file, run['id'], spec.get('no_tools', False))
            run.update(status='running', started_at=now(), workspace=str(workspace), run_directory=str(folder),
                       timeout_seconds=None, max_turns=None,
                       timeout_policy='global_unlimited')
            self.store.save(run); self.emit('run', run)
            begin = time.perf_counter()
            if relay is not None:
                self._register_relay(run['id'], relay, begin)
            self._begin_monitor(run, begin, folder)
            use_stdin = (agent == 'pi') or bool(generic_spec and generic_spec.stdin_prompt)
            process = subprocess.Popen(args, cwd=workspace, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       stdin=subprocess.PIPE if use_stdin else None,
                                       text=True, encoding='utf-8', errors='replace', creationflags=CREATE_FLAGS, bufsize=1)
            if use_stdin:
                try:
                    process.stdin.write(prompt_file.read_text('utf-8'))
                    process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
            ioqueue = queue.Queue()

            def drain(stream, kind):
                try:
                    for line in iter(stream.readline, ''): ioqueue.put((kind, line))
                finally:
                    stream.close()
                    ioqueue.put((kind, None))
            for stream, kind in ((process.stdout, 'out'), (process.stderr, 'err')):
                threading.Thread(target=drain, args=(stream, kind), daemon=True).start()
            finished = set()
            plain_lines = []
            json_events = 0
            output = (folder / 'events.jsonl').open('w', encoding='utf-8')
            errors = (folder / 'stderr.log').open('w', encoding='utf-8')
            try:
                while len(finished) < 2 or process.poll() is None:
                    if self.cancelled.is_set() and process.poll() is None:
                        run['status'] = 'cancelled'; stop_process(process)
                        if not cancelled_noted and self.monitor.active:
                            try:
                                self.monitor.note_interrupt('cancelled', time.perf_counter())
                            except Exception:
                                pass
                            cancelled_noted = True
                    try: kind, line = ioqueue.get(timeout=.15)
                    except queue.Empty: continue
                    if line is None: finished.add(kind); continue
                    clean = redact(line, secrets)
                    stream_log = output if kind == 'out' else errors
                    stream_log.write(clean); stream_log.flush()
                    if kind == 'out':
                        try:
                            event = json.loads(clean)
                            if not isinstance(event, dict):
                                plain_lines.append(clean.rstrip('\r\n'))
                                continue
                            json_events += 1
                            parser.consume(event)
                            if self.monitor.active:
                                at = time.perf_counter()
                                self.monitor.note_agent_event(event, at)
                                self.monitor.sync_tools(parser.observer, at)
                            if event.get('type') in ('result', 'tool_execution_start', 'assistant', 'system'):
                                self.emit('log', {'run_id': run['id'], 'text': event.get('subtype') or event.get('type')})
                        except ValueError:
                            plain_lines.append(clean.rstrip('\r\n'))
                    elif clean.strip():
                        self.emit('log', {'run_id': run['id'], 'text': clean.strip()[:200]})
            finally: output.close(); errors.close()
            run['elapsed_seconds'] = round(time.perf_counter() - begin, 3)
            run['exit_code'] = process.wait()
            if generic_spec is not None and not parser.result and plain_lines:
                parser.result = '\n'.join(plain_lines).strip()
            if run['status'] == 'running':
                if generic_spec is not None and (generic_spec.output_format == 'text' or json_events == 0):
                    ok = (process.returncode == 0) and not parser.error
                else:
                    ok = (process.returncode == 0) and parser.completed and not parser.error
                run['status'] = 'completed' if ok else 'failed'
                if run['status'] == 'failed':
                    run['error'] = redact(parser.error or 'CLI 未返回成功终止事件；请查看原始日志。', secrets)
            run['result_text'] = redact(parser.result, secrets)
            run['observed_model'] = parser.observed_model
            run['native_usage'] = parser.native_usage
            run['native_init'] = parser.init_metadata
            run['native_api_ms'], run['native_turns'] = parser.api_ms, parser.turns
            run['native_tool_calls'] = parser.tool_calls if not parser.observation_errors else None
            observations = parser.observations()
            run['observations'] = observations
            run['native_repeated_actions'] = observations.get('repeated_actions')
            if run['status'] == 'completed':
                self._validate(run, workspace)
        except Exception as error:
            run.update(status='cancelled' if self.cancelled.is_set() else 'failed', error=redact(str(error)))
            if self.monitor.active:
                try:
                    self.monitor.note_anomaly('exception', str(error), time.perf_counter())
                except Exception:
                    pass
        finally:
            self._unregister_relay(run['id'])
            records = []
            monitor_records = []
            if relay:
                relay.close()
                # All clients have consumed the terminal chunk before their process exits.
                records = copy.deepcopy(relay.records)
                monitor_records = copy.deepcopy(records)
                run['metrics'] = aggregate_requests(relay.records, begin or time.perf_counter())
                run['requests'] = records
                for r in run['requests']:
                    # Observational offsets only; preserve existing CLI-relative field.
                    request_start = r.get('begin_perf')
                    if request_start is not None and begin is not None:
                        r['request_offset_seconds'] = round(request_start - begin, 3)
                    if r.get('first_token_at') is not None:
                        first_token = r.pop('first_token_at')
                        if begin is not None:
                            r['first_token_seconds_from_cli_start'] = round(first_token - begin, 3)
                        if request_start is not None:
                            r['first_token_seconds_from_request_start'] = round(
                                first_token - request_start, 3)
            run.update(ended_at=now())
            try:
                summary = self.monitor.finish(run, monitor_records or records, run.get('status'),
                                              time.perf_counter() if begin else 0)
                if summary:
                    run['monitor'] = summary
            except Exception:
                # Monitoring is passive; never turn a successful run into a failure.
                pass
            self._monitor_run_id = None
            self.store.save(run); self.emit('run_done', run)

    def _validate(self, run, workspace):
        spec = run['spec']
        checks = []
        if spec.get('expected_text', '').strip():
            checks.append({'type': 'contains', 'passed': spec['expected_text'] in run.get('result_text', '')})
        if spec.get('validation_command', '').strip():
            run['status'] = 'validating'; self.store.save(run); self.emit('run', run)
            self.emit('log', {'run_id': run['id'], 'text': '正在运行用户指定的校验命令'})
            validation_start = time.perf_counter()
            process = subprocess.Popen(['pwsh', '-NoProfile', '-NonInteractive', '-Command', spec['validation_command']],
                                       cwd=workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       creationflags=CREATE_FLAGS)
            validation_error = None
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    if self.cancelled.is_set():
                        validation_error = '校验已取消'; run['status'] = 'cancelled'; stop_process(process)
            checks.append({'type': 'command', 'passed': process.returncode == 0 and not validation_error,
                           'exit_code': process.returncode, 'error': validation_error,
                           'stdout': redact(stdout.decode('utf-8', errors='replace'))[-20000:],
                           'stderr': redact(stderr.decode('utf-8', errors='replace'))[-10000:],
                           'duration_seconds': round(time.perf_counter() - validation_start, 3)})
            if run['status'] == 'validating': run['status'] = 'completed'
        run['checks'] = checks
        run['grade'] = ('passed' if all(x['passed'] for x in checks) else 'failed') if checks else 'ungraded'
