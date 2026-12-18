"""Agent discovery, model summaries and local run records."""
from __future__ import annotations

import collections
import copy
import contextlib
import csv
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
import stat
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from observations import ObservationCollector
import runtime_monitor as RM

APP_HOME = pathlib.Path(os.environ.get('AGENT_BENCH_HOME')
                        or pathlib.Path(__file__).resolve().parent).resolve()
USER_HOME = pathlib.Path.home()
MODEL = os.environ.get('AGENT_BENCH_MODEL') or 'deepseek-v4.1-flash'
UPSTREAM = 'https://opencode.ai/zen/go/v1/chat/completions'
AGENTS = {
    'codex': 'Codex',
    'claude': 'Claude CLI',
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
    'claude': 'CLI',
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
    'ollama': 'Local CLI',
}
CLI_COMMANDS = {
    'codex': ('codex', 'codex.cmd', 'codex.exe'),
    'claude': ('claude', 'claude.cmd', 'claude.exe'),
    'antigravity': ('agy', 'agy.exe'),
    'qoder': ('qodercli', 'qodercli.cmd', 'qodercli.exe', 'qoder', 'qoder.cmd', 'qoder.exe'),
    'codebuddy': ('codebuddy', 'codebuddy.cmd', 'codebuddy.exe'),
    'workbuddy': ('workbuddy', 'workbuddy.cmd', 'workbuddy.exe'),
    'workbuddy-ai': ('workbuddyai', 'workbuddyai.cmd', 'workbuddyai.exe', 'workbuddy-ai'),
    'pi': ('pi', 'pi.cmd', 'pi.exe'),
    'opencode': ('opencode', 'opencode-cli', 'opencode.exe', 'opencode-cli.exe'),
    'dsh': ('dsh', 'dsh.cmd', 'dsh.exe'),
    'zcode': ('zcode', 'zcode.cmd', 'zcode.exe'),
    'trae-cn': ('trae-cn', 'trae-cn.cmd', 'trae-cn.exe'),
    'ollama': ('ollama', 'ollama.exe'),
}
PI_ROOT = pathlib.Path(os.environ.get('AGENT_BENCH_PI_ROOT') or USER_HOME / 'AppData/Local/Programs/PiAgentDesktop')
QODER_EXE = pathlib.Path(os.environ.get('AGENT_BENCH_QODER_EXE') or USER_HOME / 'AppData/Local/Programs/Qoder/Qoder.exe')
WORKBUDDY_EXE = pathlib.Path(os.environ.get('AGENT_BENCH_WORKBUDDY_EXE') or USER_HOME / 'AppData/Local/Programs/WorkBuddy/WorkBuddy.exe')
WORKBUDDY_AI_EXE = pathlib.Path(os.environ.get('AGENT_BENCH_WORKBUDDY_AI_EXE') or USER_HOME / 'AppData/Local/Programs/WorkBuddyAI/WorkBuddyAI.exe')
ZCODE_EXE = pathlib.Path(os.environ.get('AGENT_BENCH_ZCODE_EXE') or USER_HOME / 'AppData/Local/Programs/ZCode/ZCode.exe')
DSH_EXE = pathlib.Path(os.environ.get('AGENT_BENCH_DSH_EXE') or USER_HOME / 'AppData/Local/Programs/DeepSeek Harness/deepseek-harness-desktop.exe')
CLAUDE_UPSTREAM = 'https://opencode.ai/inference/go/anthropic/v1/messages'
TZ = timezone(timedelta(hours=8))
CREATE_FLAGS = (getattr(subprocess, 'CREATE_NO_WINDOW', 0) |
                getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))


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


def pi_program():
    """Locate Pi across the flat (<=1.2) and nested (>=1.5) install layouts."""
    candidates = [PI_ROOT / 'Pi Agent Desktop' / 'Pi Agent Desktop.exe',
                  PI_ROOT / 'Pi Agent Desktop.exe']
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    for candidate in PI_ROOT.glob('*/Pi Agent Desktop.exe'):
        if candidate.is_file():
            return candidate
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


def paths(agent):
    if agent == 'codex':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/OpenAI/Codex/bin/codex.exe',
            shutil.which('codex'),
        ], USER_HOME / 'AppData/Local/Programs/OpenAI/Codex/bin/codex.exe')
        return prog, USER_HOME / '.codex'
    if agent == 'claude':
        prog = _first_existing([
            USER_HOME / 'AppData/Roaming/npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe',
            shutil.which('claude'),
        ], USER_HOME / 'AppData/Roaming/npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe')
        return prog, USER_HOME / '.claude'
    if agent == 'antigravity':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/antigravity/Antigravity.exe',
            shutil.which('agy'),
        ], USER_HOME / 'AppData/Local/Programs/antigravity/Antigravity.exe')
        return prog, USER_HOME / '.gemini/antigravity'
    if agent == 'codebuddy':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/codebuddy/bin/codebuddy.exe',
            shutil.which('codebuddy'),
        ], USER_HOME / 'AppData/Local/codebuddy/bin/codebuddy.exe')
        return prog, USER_HOME / '.codebuddy'
    if agent == 'qoder':
        prog = _first_existing([
            QODER_EXE,
            shutil.which('qodercli'),
            shutil.which('qoder'),
        ], QODER_EXE)
        return prog, USER_HOME / '.qoder'
    if agent == 'workbuddy':
        prog = _first_existing([
            WORKBUDDY_EXE,
            shutil.which('workbuddy'),
        ], WORKBUDDY_EXE)
        return prog, USER_HOME / '.workbuddy'
    if agent == 'workbuddy-ai':
        prog = _first_existing([
            WORKBUDDY_AI_EXE,
            shutil.which('workbuddyai'),
        ], WORKBUDDY_AI_EXE)
        return prog, USER_HOME / '.workbuddy-ai'
    if agent == 'pi':
        base = pi_program()
        prog = _first_existing([base, shutil.which('pi')], base)
        return prog, USER_HOME / '.pi/agent'
    if agent == 'opencode':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/ai.opencode.desktop/OpenCode.exe',
            shutil.which('opencode'),
        ], USER_HOME / 'AppData/Local/Programs/ai.opencode.desktop/OpenCode.exe')
        return prog, USER_HOME / '.local/share/opencode'
    if agent == 'dsh':
        prog = _first_existing([
            DSH_EXE,
            USER_HOME / 'AppData/Local/Programs/DSH Desktop/DSH Desktop.exe',
            shutil.which('dsh'),
        ], DSH_EXE)
        return prog, USER_HOME / '.dsh'
    if agent == 'zcode':
        prog = _first_existing([
            ZCODE_EXE,
            shutil.which('zcode'),
        ], ZCODE_EXE)
        return prog, USER_HOME / '.zcode'
    if agent == 'trae-cn':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/Trae CN/Trae CN.exe',
            USER_HOME / 'AppData/Local/Programs/Trae CN/bin/trae-cn.cmd',
        ], USER_HOME / 'AppData/Local/Programs/Trae CN/Trae CN.exe')
        return prog, USER_HOME / '.trae-cn'
    if agent == 'ollama':
        prog = _first_existing([
            USER_HOME / 'AppData/Local/Programs/Ollama/ollama.exe',
            shutil.which('ollama'),
        ], USER_HOME / 'AppData/Local/Programs/Ollama/ollama.exe')
        return prog, USER_HOME / '.ollama'
    return pi_program(), USER_HOME / '.pi/agent'


def which_cli(agent):
    """Resolve an Agent's CLI shim from PATH, or ``None`` when it is not on PATH."""
    for name in CLI_COMMANDS.get(agent, ()):
        found = shutil.which(name)
        if found:
            return found
    return None


def has_local_data(path):
    """True when ``path`` is a directory tree that actually contains files.

    The root itself may be a symlink / junction, but symlinks, Windows
    junctions and other reparse points inside the tree are never followed so
    files outside the selected root are not counted. Empty directories and
    directory-only leftovers from an uninstalled Agent do not count either;
    only finding a real file returns True.
    """
    if not path:
        return False
    try:
        root = pathlib.Path(os.path.abspath(path))
        if not root.is_dir():
            return False
    except OSError:
        return False
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if reparse_flag and (getattr(info, 'st_file_attributes', 0) & reparse_flag):
                        continue
                    mode = getattr(info, 'st_mode', 0)
                    if stat.S_ISREG(mode):
                        return True
                    if stat.S_ISDIR(mode):
                        stack.append(pathlib.Path(entry.path))
        except OSError:
            continue
    return False


def cli_available(agent, *, program=None):
    """True when an executable or PATH CLI for this Agent is available locally."""
    if agent not in AGENTS:
        return False
    if program is None:
        program, _ = paths(agent)
    try:
        if program and pathlib.Path(program).is_file():
            return True
    except OSError:
        pass
    return bool(which_cli(agent))


def agent_installed(agent, *, program=None, home=None):
    """True when this Agent exists locally.

    Presence requires either an executable (resolved by ``paths`` or a PATH
    CLI) or a local config/session directory containing real files; empty
    leftover directories are ignored. ``AGENT_BENCH_<AGENT>_ROOT`` overrides
    only the local data directory and does not hide an existing executable or
    PATH CLI.
    """
    if agent not in AGENTS:
        return False
    if program is None and home is None:
        env_root = os.environ.get('AGENT_BENCH_' + agent.upper().replace('-', '_') + '_ROOT')
        if env_root:
            home = pathlib.Path(env_root)
    resolved_program, resolved_home = paths(agent)
    program = resolved_program if program is None else program
    home = resolved_home if home is None else home
    if cli_available(agent, program=program):
        return True
    try:
        return has_local_data(home)
    except OSError:
        return False


def installed_agents(agents=None):
    """Agent keys that exist on this machine, skipping uninstalled ones."""
    return [agent for agent in (AGENTS if agents is None else agents)
            if agent_installed(agent)]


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


def cli_version(agent):
    program, home = paths(agent)
    try:
        if agent == 'qoder':
            ver_dir = program.parent / '.qoder-versions'
            if ver_dir.is_dir():
                versions = sorted([p.name for p in ver_dir.iterdir() if p.is_dir()], reverse=True)
                if versions:
                    return f'Desktop {versions[0]}'
            env = {**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}
            result = short_process([str(program), str(pathlib.Path(__file__).with_name('cli_metadata.cjs')), 'qoder'], env=env, timeout=10)
            meta = json.loads(result.stdout)
            return 'SDK ' + meta['sdk_version'] + ' / Desktop ' + meta['desktop_version']
        if agent == 'antigravity':
            vf = program.parent / 'version'
            if vf.is_file():
                v = vf.read_text('utf-8', errors='replace').strip()
                if v:
                    return v[:80]
            return _exe_file_version(program) or '未报告'
        if agent == 'trae-cn':
            mf = read_json(program.parent / 'manifest.json', {})
            if mf.get('appVersion'):
                return str(mf['appVersion'])
            return _exe_file_version(program) or '未报告'
        if agent == 'opencode':
            cli_dir = USER_HOME / 'AppData/Roaming/ai.opencode.desktop/cli'
            if cli_dir.is_dir():
                vers = sorted([p.name for p in cli_dir.iterdir() if p.is_dir()], reverse=True)
                if vers:
                    return vers[0].split('-', 1)[0]
            meta = _opencode_latest_session_meta(home)
            if meta.get('version'):
                return str(meta['version'])
            return _exe_file_version(program) or '未报告'
        if agent in ('workbuddy', 'workbuddy-ai', 'zcode', 'dsh'):
            return _exe_file_version(program) or '未报告'
        if agent == 'pi':
            settings = read_json(home / 'settings.json', {})
            if settings.get('lastChangelogVersion'):
                return str(settings['lastChangelogVersion'])
            env = {**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}
            return short_process([str(program), str(pi_cli_bundle(program)), '--version'], env=env, timeout=10).stdout.strip()[:200] or '未报告'
        if agent == 'ollama':
            out = short_process([str(program), '--version'], timeout=6)
            combined = (out.stdout or '') + ' ' + (out.stderr or '')
            m = re.search(r'version is\s+([0-9][^\s]+)', combined, re.I)
            return m.group(1) if m else (combined.strip()[:80] or '未报告')
        if not program.is_file():
            return '未安装'
        return short_process([str(program), '--version'], timeout=8).stdout.strip()[:200] or '未报告'
    except Exception:
        return '未报告'


def _catalog_entry(model_id):
    if not model_id:
        return {}
    catalog = read_json(APP_HOME / 'data/model-catalog.json', {})
    needle = str(model_id).strip().lower()
    tail = needle.split('/', 1)[-1].split(':', 1)[-1]
    for m in catalog.get('data', []):
        ident = str(m.get('id') or '').lower()
        if ident in (needle, tail):
            return m
    return {}


def _strip_model_prefix(raw):
    text = str(raw or '').strip()
    if '/' in text:
        return text.split('/', 1)[1]
    if ':' in text:
        return text.split(':', 1)[1]
    return text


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
    output = None
    effort = None
    thinking_mode = None
    runtime_params = {}
    capabilities = None

    if agent == 'codex':
        source = home / 'config.toml'
        cfg = _read_toml(source)
        req_model = cfg.get('model') or ''
        selected = req_model
        provider_name = cfg.get('model_provider') or 'OpenAI'
        protocol = 'OpenAI Responses'
        effort = cfg.get('model_reasoning_effort') or cfg.get('reasoning_effort')
        if cfg.get('model_context_window'):
            try:
                context = int(cfg['model_context_window']) or None
            except (TypeError, ValueError):
                pass
        if cfg.get('service_tier'):
            runtime_params['service_tier'] = cfg['service_tier']
        if cfg.get('approval_policy'):
            runtime_params['approval'] = cfg['approval_policy']
        if cfg.get('sandbox_mode'):
            runtime_params['sandbox'] = cfg['sandbox_mode']
        capabilities = {'tools': True, 'reasoning': True, 'structured_output': True}
    elif agent == 'codebuddy':
        settings = read_json(home / 'settings.json', {})
        source = home / 'models.json'
        selected = str(settings.get('model') or f'custom-local:{MODEL}')
        req_model = _strip_model_prefix(selected)
        model = _pick_custom_model_list(read_json(source, {}), req_model)
        if not req_model and model.get('id'):
            req_model = str(model['id'])
            selected = 'custom-local:' + req_model
        endpoint, protocol = model.get('url'), 'OpenAI Chat Completions'
        provider_name = model.get('vendor') or ('OpenCode Go' if 'opencode.ai' in str(endpoint or '') else 'Custom')
        context, output = model.get('maxInputTokens'), model.get('maxOutputTokens')
        effort = settings.get('reasoningEffort') or (model.get('reasoning') or {}).get('defaultEffort')
        if model.get('supportsReasoning'):
            thinking_mode = 'enabled'
        capabilities = {
            'tools': bool(model.get('supportsToolCall', True)),
            'reasoning': bool(model.get('supportsReasoning', True)),
            'structured_output': True,
        }
    elif agent == 'claude':
        source = home / 'settings.json'
        settings = read_json(source, {})
        env = settings.get('env') or {}
        req_model = str(settings.get('model') or env.get('ANTHROPIC_MODEL') or MODEL)
        selected = req_model
        endpoint = env.get('ANTHROPIC_BASE_URL')
        protocol = 'Anthropic Messages'
        provider_name = 'OpenCode Go' if 'opencode.ai' in str(endpoint or '') else 'Anthropic'
        try:
            context = int(env.get('CLAUDE_CODE_MAX_CONTEXT_TOKENS') or 0) or None
        except (TypeError, ValueError):
            context = None
        try:
            output = int(env.get('CLAUDE_CODE_MAX_OUTPUT_TOKENS') or 64000) or None
        except (TypeError, ValueError):
            output = 64000
        effort = settings.get('effortLevel') or env.get('CLAUDE_CODE_EFFORT_LEVEL')
        if settings.get('alwaysThinkingEnabled'):
            thinking_mode = 'always'
            runtime_params['thinking'] = 'always'
        capabilities = {'tools': True, 'reasoning': True, 'structured_output': True}
    elif agent == 'antigravity':
        source = USER_HOME / '.gemini/config/config.json'
        cfg = read_json(source, {})
        user_settings = cfg.get('userSettings') or {}
        provider_name = 'Google Antigravity'
        protocol = 'Gemini Agent RPC'
        req_model = str(user_settings.get('defaultModel') or 'gemini-4-neon-high')
        selected = req_model
        effort = 'high' if 'high' in req_model.lower() else 'auto'
        thinking_mode = 'adaptive'
        if user_settings.get('autoExecutionPolicy'):
            runtime_params['auto_exec'] = str(user_settings['autoExecutionPolicy']).rsplit('_', 1)[-1].lower()
        capabilities = {'tools': True, 'reasoning': True, 'structured_output': True}
    elif agent == 'qoder':
        source = home / 'settings.json'
        settings = read_json(source, {})
        model_cfg = settings.get('model') if isinstance(settings.get('model'), dict) else {}
        selected = str(model_cfg.get('name') or f'opencode-go/{MODEL}')
        req_model = _strip_model_prefix(selected)
        prov_key = selected.split('/', 1)[0] if '/' in selected else 'opencode-go'
        provider = (settings.get('providers') or {}).get(prov_key) or (settings.get('providers') or {}).get('opencode-go') or {}
        model = next((m for m in provider.get('models', []) if m.get('model') == req_model), {})
        endpoint = provider.get('baseUrl')
        protocol = provider.get('protocol') or 'OpenAI Chat Completions'
        provider_name = 'OpenCode Go' if prov_key == 'opencode-go' else prov_key
        context = model.get('contextWindow')
        output = model.get('maxOutputTokens')
        prefs = (model_cfg.get('preferences') or {}).get(selected) or {}
        effort = ((prefs.get('reasoning') or {}).get('effort')
                  or ('max' if provider else None))
        if (prefs.get('reasoning') or {}).get('enabled') is True:
            thinking_mode = 'enabled'
    elif agent in ('workbuddy', 'workbuddy-ai'):
        source = home / 'models.json'
        settings = read_json(home / 'settings.json', {})
        model = _pick_custom_model_list(read_json(source, []), settings.get('model') or MODEL)
        req_model = str(model.get('id') or settings.get('model') or '')
        selected = ('custom-local:' + req_model) if req_model else ''
        endpoint = model.get('url')
        protocol = 'OpenAI Chat Completions' if endpoint else 'WorkBuddy Cloud'
        provider_name = model.get('vendor') or ('WorkBuddy 云端' if agent == 'workbuddy' else 'WorkBuddy AI Cloud')
        context = model.get('maxInputTokens')
        output = model.get('maxOutputTokens')
        effort = (model.get('reasoning') or {}).get('defaultEffort')
        if model.get('supportsReasoning'):
            thinking_mode = 'enabled'
        capabilities = {
            'tools': bool(model.get('supportsToolCall', True)),
            'reasoning': bool(model.get('supportsReasoning', True)),
            'structured_output': True,
        }
    elif agent == 'pi':
        source = home / 'models.json'
        settings = read_json(home / 'settings.json', {})
        prov_key = str(settings.get('defaultProvider') or 'opencode-go')
        req_model = str(settings.get('defaultModel') or MODEL)
        selected = f'{prov_key}/{req_model}'
        provider = (read_json(source, {}).get('providers') or {}).get(prov_key) or {}
        model = next((m for m in provider.get('models', []) if m.get('id') == req_model), {})
        endpoint = provider.get('baseUrl') or model.get('baseUrl')
        protocol = provider.get('api') or model.get('api') or 'openai-completions'
        provider_name = 'OpenCode Go' if prov_key == 'opencode-go' else prov_key
        context = model.get('contextWindow')
        output = model.get('maxTokens')
        effort = (settings.get('modelThinkingLevels') or {}).get(selected) or settings.get('defaultThinkingLevel')
        if isinstance(model.get('samplingParams'), dict):
            for k, v in model['samplingParams'].items():
                if v is not None and k not in ('max_tokens', 'maxTokens'):
                    runtime_params[k] = v
        if model.get('reasoning'):
            thinking_mode = 'enabled'
    elif agent == 'opencode':
        cfg_file = USER_HOME / '.config/opencode/opencode.json'
        cfg = read_json(cfg_file, {})
        meta = _opencode_latest_session_meta(home)
        source = cfg_file if cfg_file.is_file() else (home / 'opencode.db')
        req_model = str(cfg.get('model') or meta.get('model') or '')
        prov_key = str(meta.get('provider') or ('opencode-go' if req_model else ''))
        selected = f'{prov_key}/{req_model}' if prov_key and req_model else req_model
        provider_name = 'OpenCode Go' if prov_key == 'opencode-go' else (prov_key or 'OpenCode')
        protocol = 'OpenCode Agent SDK'
        effort = meta.get('effort') or None
        if meta.get('agent_mode'):
            runtime_params['agent_mode'] = meta['agent_mode']
        capabilities = {'tools': True, 'reasoning': True, 'structured_output': True}
    elif agent == 'dsh':
        dsh_def, source = _read_dsh_default_model(home)
        req_model = dsh_def.get('model') or ''
        provider_name = dsh_def.get('provider') or 'DeepSeek Official'
        selected = f'{provider_name}/{req_model}' if req_model else ''
        protocol = 'DeepSeek Harness'
        effort = dsh_def.get('reasoningEffort')
        thinking_mode = 'enabled' if effort and effort not in ('none', 'off') else None
        capabilities = {'tools': True, 'reasoning': True, 'structured_output': True}
    elif agent == 'zcode':
        source = home / 'v2/provider_config.json'
        cfg = (read_json(source, {}).get('config') or {})
        sel = cfg.get('defaultModelSelection') or {}
        req_model = str(sel.get('modelId') or '')
        provider_name = str(sel.get('providerId') or 'ZCode')
        selected = f'{provider_name}/{req_model}' if req_model else ''
        protocol = 'ZCode Agent API'
        thinking_mode = 'enabled' if read_json(home / 'v2/setting.json', {}).get('messageStreamShowReasoning') else None
        capabilities = {'tools': True, 'reasoning': True, 'structured_output': True}
    elif agent == 'trae-cn':
        source = USER_HOME / 'AppData/Roaming/Trae CN/User/settings.json'
        manifest = read_json(program.parent / 'manifest.json', {})
        provider_name = 'Trae CN Cloud'
        protocol = 'Trae IDE Agent'
        req_model = 'Trae Auto'
        selected = 'trae-cn/auto'
        if manifest.get('channel'):
            runtime_params['channel'] = manifest['channel']
        capabilities = {'tools': True, 'reasoning': True}
    elif agent == 'ollama':
        source = home / 'models/manifests'
        local_models = _ollama_local_models(home)
        provider_name = 'Ollama Local'
        protocol = 'Ollama REST / OpenAI'
        endpoint = 'http://127.0.0.1:11434'
        req_model = local_models[0] if local_models else ''
        selected = req_model
        runtime_params['local_models'] = len(local_models)
        capabilities = {'tools': True, 'reasoning': False}

    offered = _catalog_entry(req_model)
    if offered:
        limits = offered.get('limit') or {}
        if not context and limits.get('context'):
            context = limits['context']
        if not output and limits.get('output'):
            output = limits['output']
        if capabilities is None:
            capabilities = offered.get('capabilities')

    snapshot = {
        'agent': agent,
        'label': AGENTS.get(agent, agent),
        'kind': AGENT_KINDS.get(agent, 'CLI'),
        'executable': str(program),
        'installed': cli_available(agent, program=program),
        'cli_version': cli_version(agent),
        'config_source': str(source),
        'provider': provider_name or '未配置',
        'protocol': protocol or '未配置',
        'selected_model': selected,
        'request_model': req_model,
        'default_model': req_model,
        'active_model': req_model,
        'catalog_name': offered.get('name') or req_model,
        'canonical_id': offered.get('canonical_id'),
        'endpoint': endpoint,
        'context_window': context,
        'max_output_tokens': output,
        'reasoning_effort': effort,
        'thinking_mode': thinking_mode,
        'runtime_params': runtime_params,
        'runtime_active': False,
        'runtime_state': 'stopped',
        'runtime_status_text': '未运行 · 默认模型',
        'model_source': 'default',
        'capabilities': capabilities,
        'modalities': offered.get('modalities'),
        'catalog_limits': offered.get('limit'),
        'skills': [],
        'captured_at': now(),
        'adapter': 'isolated config snapshot / upstream usage relay',
    }
    if with_hash and program.is_file():
        h = hashlib.sha256()
        with program.open('rb') as f:
            for block in iter(lambda: f.read(1024 * 1024), b''):
                h.update(block)
        snapshot['executable_sha256'] = h.hexdigest()
    return snapshot


def resolve_agent_model_state(config_snapshot, live_snapshot=None, active_run=None):
    """Overlay live runtime model parameters onto a default agent config snapshot.

    When the agent is actively running (via a Bench CLI run or a live host
    process/session), returns the real-time running model and every observed
    live parameter (context window/usage, max output tokens, reasoning effort,
    thinking mode, sampling/runtime parameters, TPS, PID).
    When the agent is NOT running, strictly returns the agent's default model
    and default configuration parameters.
    """
    base = copy.deepcopy(config_snapshot or {})
    agent = base.get('agent') or ''
    default_model = base.get('default_model') or base.get('request_model') or ''
    base['default_model'] = default_model
    base['active_model'] = default_model
    base['request_model'] = default_model
    base['runtime_active'] = False
    base['runtime_state'] = 'stopped'
    base['runtime_status_text'] = '未运行 · 默认模型'
    base['model_source'] = 'default'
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
        live_model = (last_req.get('response_model') or last_req.get('request_model')
                      or run_meta.get('request_model') or default_model)
        base['runtime_active'] = True
        base['runtime_state'] = 'running'
        base['runtime_status_text'] = '运行中 · Bench 任务'
        base['model_source'] = 'live' if live_model else 'default'
        base['active_model'] = live_model or default_model
        base['request_model'] = base['active_model']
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
    process_running = bool(source and source.get('running'))
    if not process_running and not running_sessions:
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
        if has_live_model:
            base['model_source'] = 'live'
            base['active_model'] = raw_model
            base['request_model'] = raw_model
            offered = _catalog_entry(raw_model)
            if offered:
                limits = offered.get('limit') or {}
                if not live_item.get('context_window') and limits.get('context'):
                    base['context_window'] = limits['context']
                if not live_params.get('max_output_tokens') and limits.get('output'):
                    base['max_output_tokens'] = limits['output']
        if live_item.get('context_window'):
            base['context_window'] = live_item['context_window']
        if live_item.get('context_ratio') is not None:
            base['context_ratio'] = live_item['context_ratio']
        if live_item.get('last_input_tokens'):
            base['last_input_tokens'] = live_item['last_input_tokens']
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
        base['runtime_status_text'] = '进程在线 · 默认模型'
        base['model_source'] = 'default'
        base['live_status'] = 'idle'
        base['live_status_text'] = '进程在线'

    base['runtime_params'] = params
    return base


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
