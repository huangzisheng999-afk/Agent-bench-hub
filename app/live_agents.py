"""Read-only live view of desktop agents already running on this machine.

The desktop products write their own session journals; this module only tails
those files and never writes to them, never calls a model and never talks to
the network.  Four adapters are implemented:

* ``qoder``        Qoder desktop / CLI  -> ``%USERPROFILE%\\.qoder\\projects``
* ``workbuddy``    WorkBuddy            -> ``%USERPROFILE%\\.workbuddy\\projects``
* ``workbuddy-ai`` WorkBuddy AI         -> ``%USERPROFILE%\\.workbuddy-ai\\projects``
* ``pi``           Pi Agent Desktop     -> ``%USERPROFILE%\\.pi\\agent\\sessions``

Each adapter maps its native JSONL into one normalized state: identity,
model, turn/tool counters, token accounting, context usage, tool timeline and
a bounded event feed.  Everything is computed from events that already exist,
so observing an agent cannot change what the agent does.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

try:  # shared with the runtime monitor so tool families and intervals stay consistent
    from runtime_monitor import (
        CATEGORY_ORDER as _RM_CATEGORY_ORDER,
        DEFAULT_CONFIG as _RM_DEFAULT_CONFIG,
        classify_tool,
        union_seconds as _rm_union_seconds,
    )
    CATEGORY_LABELS = dict(_RM_DEFAULT_CONFIG['category_labels'])
except Exception:  # pragma: no cover - standalone fallback
    _rm_union_seconds = None
    CATEGORY_LABELS = {
        'terminal': 'Terminal / CLI',
        'browser': 'Browser',
        'mcp': 'MCP',
        'filesystem': 'Filesystem',
        'github': 'GitHub',
        'other': '其他工具',
    }
    def classify_tool(name):
        raw = str(name or '').lower()
        if raw.startswith('mcp'):
            return 'mcp'
        if any(k in raw for k in ('bash', 'shell', 'terminal', 'powershell')):
            return 'terminal'
        if any(k in raw for k in ('read', 'write', 'edit', 'file', 'glob', 'grep')):
            return 'filesystem'
        return 'other'

INITIAL_READ_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 2 * 1024 * 1024
DEFAULT_SESSION_WINDOW = 12 * 3600
DEFAULT_SESSIONS_PER_ADAPTER = 6
MAX_GENERATION_SECONDS = 240.0
MODEL_SPEED_WINDOW = 180.0
ACTIVE_SESSION_GRACE_SECONDS = 600.0


@dataclass(frozen=True)
class Adapter:
    key: str
    label: str
    process_names: tuple
    root_name: str
    accent: str = 'moss'
    edition: str = ''
    root: Path | None = None
    sessions_subdir: str = 'projects'
    session_id_sep: str = ''
    session_glob: str = ''
    kind: str = 'Desktop'
    sqlite_db: str = ''
    zstd_sessions: bool = False
    exe_include: tuple = ()
    exe_exclude: tuple = ()

    @property
    def data_root(self):
        if self.root is not None:
            return Path(self.root)
        env = os.environ.get('AGENT_BENCH_' + self.key.upper().replace('-', '_') + '_ROOT')
        if env:
            return Path(env)
        return Path.home() / self.root_name

    @property
    def sessions_root(self):
        return self.data_root / self.sessions_subdir if self.sessions_subdir else self.data_root

    def session_id_for(self, name):
        text = str(name or '').lower()
        if self.session_id_sep and self.session_id_sep in text:
            text = text.rsplit(self.session_id_sep, 1)[-1]
        return text


ADAPTERS = (
    Adapter('codex', 'Codex', ('codex.exe', 'ChatGPT.exe'), '.codex', 'slate',
            sessions_subdir='sessions', session_glob='*/*/*/rollout-*.jsonl',
            kind='Desktop + CLI'),
    Adapter('claude', 'Claude', ('claude.exe',), '.claude', 'clay',
            sessions_subdir='projects', kind='Desktop + CLI'),
    Adapter('antigravity', 'Antigravity', ('Antigravity.exe',),
            os.path.join('.gemini', 'antigravity'), 'cobalt',
            sessions_subdir='brain',
            session_glob='*/.system_generated/logs/transcript.jsonl',
            kind='Desktop + Agent'),
    Adapter('qoder', 'Qoder', ('Qoder.exe', 'qodercli.exe'), '.qoder', 'sage',
            kind='Desktop + CLI'),
    Adapter('codebuddy', 'CodeBuddy', ('codebuddy.exe',), '.codebuddy', 'moss',
            kind='CLI'),
    Adapter('workbuddy', 'WorkBuddy', ('WorkBuddy.exe',), '.workbuddy', 'moss',
            edition='国内版', kind='Desktop'),
    Adapter('workbuddy-ai', 'WorkBuddy AI', ('WorkBuddyAI.exe',), '.workbuddy-ai', 'teal',
            edition='国际版', kind='Desktop'),
    Adapter('pi', 'Pi Desktop', ('Pi Agent Desktop.exe', 'pi.exe'), '.pi', 'ochre',
            sessions_subdir=os.path.join('agent', 'sessions'), session_id_sep='_',
            kind='Desktop + CLI'),
    Adapter('opencode', 'OpenCode', ('OpenCode.exe', 'opencode-cli.exe', 'opencode.exe'),
            os.path.join('.local', 'share', 'opencode'), 'plum',
            sessions_subdir='', sqlite_db='opencode.db', kind='Desktop + CLI'),
    Adapter('dsh', 'DeepSeek Harness',
            ('deepseek-harness-desktop.exe', 'DSH Tauri.exe', 'DSH Desktop.exe', 'dsh.exe'),
            '.dsh', 'harbor', sessions_subdir='sessions',
            session_glob='*/*/session.v4.jsonl.zstd', zstd_sessions=True,
            kind='Desktop + CLI'),
    Adapter('zcode', 'ZCode', ('ZCode.exe',), '.zcode', 'umber',
            sessions_subdir=os.path.join('cli', 'rollout'),
            session_glob='model-io-*.jsonl', kind='Desktop + CLI'),
    Adapter('trae-cn', 'Trae CN', ('Trae CN.exe',), '.trae-cn', 'pine',
            kind='Desktop + CLI'),
    Adapter('ollama', 'Ollama', ('ollama.exe', 'ollama app.exe'), '.ollama', 'ash',
            sessions_subdir='sessions', kind='Local CLI'),
)

_BUILTIN_ADAPTER_KEYS = frozenset(a.key for a in ADAPTERS)


def adapter_from_spec(spec):
    """Build a live_agents.Adapter from an agent_registry.AgentSpec."""
    return Adapter(
        key=spec.key,
        label=spec.label,
        process_names=tuple(spec.process_names),
        root_name=spec.data_root.name,
        accent=spec.accent or 'slate',
        edition=spec.edition or '',
        root=spec.data_root,
        sessions_subdir=spec.sessions_subdir,
        session_id_sep=spec.session_id_sep,
        session_glob=spec.session_glob,
        kind=spec.kind or 'CLI',
        sqlite_db=spec.sqlite_db,
        zstd_sessions=bool(spec.zstd_sessions),
    )


def merged_adapters(extra_specs=None):
    """Return built-in ADAPTERS plus any dynamically discovered AgentSpecs."""
    if extra_specs is None:
        try:
            import agent_registry as _AR
            extra_specs = _AR.get_discovered()
        except Exception:
            extra_specs = {}
    items = list(ADAPTERS)
    seen = {a.key for a in items}
    for key, spec in (extra_specs or {}).items():
        if key in seen:
            continue
        items.append(adapter_from_spec(spec))
        seen.add(key)
    return tuple(items)

STATUS_TEXT = {
    'tool': '工具执行中',
    'thinking': '模型生成中',
    'waiting': '等待输入',
    'idle': '空闲',
    'error': '最近一次调用失败',
    'ended': '会话已结束',
    'offline': '进程未运行',
}

EVENT_LABEL = {
    'prompt': '用户输入',
    'response': '模型回复',
    'reasoning': '思考',
    'tool_start': '工具开始',
    'tool_end': '工具结束',
    'meta': '会话信息',
    'error': '异常',
}


# --------------------------------------------------------------- value helpers
def to_epoch(value):
    """Accept epoch seconds, epoch milliseconds or an ISO-8601 string."""
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 1e12:
            number /= 1000.0
        return number
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        number = None
    if number is not None:
        if number > 1e12:
            number /= 1000.0
        return number
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def preview(value, limit=160):
    if value is None:
        return ''
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
    text = ' '.join(str(text).split())
    return text[:limit]


TITLE_MARKERS = ('附件引用', 'Attached files', 'Attached references', '<ADDITIONAL_METADATA>')
_AT_PATH_RE = re.compile(r'@\[([^\[\]]+)\]')
_WIN_DRIVE_RE = re.compile(r'^[A-Za-z]:[\\/]')


def _looks_like_path(value):
    text = str(value or '').strip()
    if not text:
        return False
    return bool(_WIN_DRIVE_RE.match(text) or text.startswith(('\\\\', '/', '~/')))


def _strip_user_request_wrapper(value):
    text = '' if value is None else str(value)
    m = re.search(r'<USER_REQUEST>\s*(.*?)\s*(?:</USER_REQUEST>|$)', text, re.DOTALL)
    if m and m.group(1).strip():
        return m.group(1)
    return re.sub(r'</?USER_REQUEST>', ' ', text)


def extract_prompt_workspace(value):
    """Extract the first workspace/file path from ``@[...]`` prompt mentions."""
    text = _strip_user_request_wrapper(value)
    for m in _AT_PATH_RE.finditer(text):
        candidate = m.group(1).strip()
        if not _looks_like_path(candidate):
            continue
        try:
            if os.path.isfile(candidate):
                parent = os.path.dirname(candidate)
                if parent:
                    return parent
        except OSError:
            pass
        return candidate
    return ''


def _extract_tool_workspace(arguments):
    """Best-effort workspace path from Antigravity tool call arguments."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (TypeError, ValueError):
            return ''
    if not isinstance(arguments, dict):
        return ''
    dir_keys = ('Cwd', 'cwd', 'DirectoryPath', 'SearchDirectory', 'SearchPath', 'workspace', 'root_dir')
    file_keys = ('TargetFile', 'AbsolutePath', 'file_path', 'path')
    for key in dir_keys:
        val = str(arguments.get(key) or '').strip()
        if _looks_like_path(val) and not _is_internal_workspace_path(val):
            try:
                if os.path.isfile(val):
                    return os.path.dirname(val) or val
            except OSError:
                pass
            return val
    for key in file_keys:
        val = str(arguments.get(key) or '').strip()
        if _looks_like_path(val) and not _is_internal_workspace_path(val):
            parent = os.path.dirname(val)
            if parent:
                return parent
    return ''


def _is_internal_workspace_path(path_text):
    low = str(path_text or '').replace('\\', '/').lower()
    return any(tok in low for tok in ('/.gemini/', '/appdata/', '/temp/', '/tmp/'))


def prompt_title(value, limit=100):
    """Drop XML prompt wrappers, ``@[path]`` mentions, and attachment blocks so the title stays a title."""
    text = _strip_user_request_wrapper(value)
    for marker in TITLE_MARKERS:
        index = text.find(marker)
        if index > 0:
            text = text[:index]
            break
    cleaned = _AT_PATH_RE.sub(
        lambda m: ' ' if _looks_like_path(m.group(1)) else m.group(0),
        text,
    )
    if cleaned.strip():
        text = cleaned
    return preview(text, limit)


def text_chars(value):
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        return sum(text_chars(item) for item in value)
    if isinstance(value, dict):
        for key in ('text', 'content', 'output'):
            if key in value:
                return text_chars(value[key])
        try:
            return len(json.dumps(value, ensure_ascii=False, default=str))
        except (TypeError, ValueError):
            return len(str(value))
    return len(str(value))


def tool_detail(arguments):
    """Short human-facing target of a tool call; never the full payload."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (TypeError, ValueError):
            for marker in ('*** Update File: ', '*** Add File: ', '*** Delete File: '):
                idx = arguments.find(marker)
                if idx >= 0:
                    line = arguments[idx + len(marker):].splitlines()[0].strip()
                    if line:
                        return preview(line)
            return preview(arguments)
    if not isinstance(arguments, dict):
        return preview(arguments)
    for key in ('cmd', 'command', 'file_path', 'path', 'query', 'url', 'pattern',
                'description', 'prompt', 'target_file', 'notebook_path'):
        value = arguments.get(key)
        if value:
            return preview(value)
    if arguments.get('session_id') is not None:
        chars = arguments.get('chars')
        if isinstance(chars, str) and chars.strip():
            return preview(f"session:{arguments['session_id']} {chars}")
        return preview(f"session:{arguments['session_id']}")
    for value in arguments.values():
        if isinstance(value, str) and value.strip():
            return preview(value)
    return ''


def _tool_fingerprint(arguments, detail=''):
    """Full-argument digest for repeat detection without bloating UI detail text."""
    if arguments is None or arguments == '':
        return detail or ''
    if isinstance(arguments, str):
        raw = arguments
    else:
        try:
            raw = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            raw = str(arguments)
    if not raw:
        return detail or ''
    return hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:16]


def _safe_int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _union_seconds(intervals):
    """Merge overlapping intervals so concurrent tool time is counted once."""
    spans = [(float(start), float(end)) for start, end in intervals
             if start is not None and end is not None and end >= start]
    if not spans:
        return 0.0
    if _rm_union_seconds is not None:
        return _rm_union_seconds(spans, start=min(s for s, _ in spans))
    spans.sort()
    total = 0.0
    last_end = None
    for start, end in spans:
        if last_end is None or start > last_end:
            total += end - start
            last_end = end
        elif end > last_end:
            total += end - last_end
            last_end = end
    return total


# Pi publishes its merged model catalog locally; only the context window is
# read, and the parsed catalog is cached by file mtime.
_PI_WINDOW_CACHE = {}
_PI_WINDOW_LOCK = threading.Lock()
_CATALOG_WINDOW_CACHE = {}

_KNOWN_FAMILY_WINDOWS = (
    ('gemini-4', 1_000_000),
    ('gemini-3', 1_000_000),
    ('gemini-2.5', 1_000_000),
    ('claude-opus-4', 1_000_000),
    ('claude-sonnet-4', 1_000_000),
    ('claude-', 200_000),
    ('glm-5', 200_000),
    ('gpt-6-luna', 258_400),
    ('gpt-6', 475_000),
    ('gpt-5', 400_000),
)


def _strip_model_prefix(model):
    raw = str(model or '').strip()
    if '/' in raw:
        raw = raw.split('/', 1)[1]
    if ':' in raw:
        raw = raw.split(':', 1)[1]
    return raw


def _catalog_model_window(model):
    if not model:
        return None
    needle = _strip_model_prefix(model).lower()
    if not needle:
        return None
    path = Path(__file__).resolve().parent / 'data' / 'model-catalog.json'
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = None
    if mtime is not None:
        cached = _CATALOG_WINDOW_CACHE.get(str(path))
        if cached is None or cached[0] != mtime:
            mapping = {}
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                data = {}
            for item in data.get('data') or []:
                if not isinstance(item, dict):
                    continue
                ident = str(item.get('id') or '').lower()
                win = _safe_int((item.get('limit') or {}).get('context'))
                if ident and win:
                    mapping[ident] = win
            cached = (mtime, mapping)
            _CATALOG_WINDOW_CACHE[str(path)] = cached
        if needle in cached[1]:
            return cached[1][needle]
    return None


def _local_config_model_window(adapter, model):
    if not model:
        return None
    root = adapter.data_root
    needle = _strip_model_prefix(model).lower()
    key = (adapter.key, str(root))
    if adapter.key == 'pi':
        return pi_model_window(root, model)
    if adapter.key in ('workbuddy', 'workbuddy-ai', 'codebuddy'):
        path = root / 'models.json'
    elif adapter.key in ('qoder', 'claude'):
        path = root / 'settings.json'
    else:
        return None
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    with _PI_WINDOW_LOCK:
        entry = _PI_WINDOW_CACHE.get(key)
        if entry is None or entry[0] != mtime:
            windows = {}
            try:
                data = json.loads(path.read_text(encoding='utf-8-sig'))
            except (OSError, ValueError):
                data = {}
            if adapter.key in ('workbuddy', 'workbuddy-ai', 'codebuddy'):
                items = data if isinstance(data, list) else (data.get('models') if isinstance(data, dict) else [])
                for item in items or []:
                    if isinstance(item, dict):
                        ident = _strip_model_prefix(item.get('id')).lower()
                        win = _safe_int(item.get('maxInputTokens') or item.get('contextWindow'))
                        if ident and win:
                            windows[ident] = win
            elif adapter.key == 'qoder' and isinstance(data, dict):
                for prov in (data.get('providers') or {}).values():
                    if not isinstance(prov, dict):
                        continue
                    for item in prov.get('models') or []:
                        if isinstance(item, dict):
                            ident = _strip_model_prefix(item.get('model') or item.get('id')).lower()
                            win = _safe_int(item.get('contextWindow') or item.get('maxInputTokens'))
                            if ident and win:
                                windows[ident] = win
            elif adapter.key == 'claude' and isinstance(data, dict):
                env = data.get('env') or {}
                default_win = _safe_int(env.get('CLAUDE_CODE_MAX_CONTEXT_TOKENS'))
                if default_win:
                    windows['__default__'] = default_win
                for opt in ((data.get('modelPicker') or {}).get('options') or []):
                    if not isinstance(opt, dict):
                        continue
                    ident = _strip_model_prefix(opt.get('model')).lower()
                    desc = str(opt.get('description') or '')
                    m = re.search(r'(\d+(?:\.\d+)?)\s*([kKmM])\s*ctx', desc)
                    if ident and m:
                        num = float(m.group(1))
                        mult = 1_000_000 if m.group(2).lower() == 'm' else 1_000
                        windows[ident] = int(round(num * mult))
            entry = (mtime, windows)
            _PI_WINDOW_CACHE[key] = entry
        windows = entry[1]
    return windows.get(needle) or windows.get('__default__')


def infer_context_window(adapter, model):
    """Best-effort read-only context window lookup from local config, catalog, or model family."""
    if not model or str(model).strip() == '—':
        return None
    win = _local_config_model_window(adapter, model)
    if win:
        return win
    win = _catalog_model_window(model)
    if win:
        return win
    low = _strip_model_prefix(model).lower()
    for prefix, limit in _KNOWN_FAMILY_WINDOWS:
        if low.startswith(prefix):
            return limit
    return None


def pi_model_window(root, model):
    if not model:
        return None
    path = Path(root) / 'agent' / 'models-store.json'
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    key = str(path)
    with _PI_WINDOW_LOCK:
        entry = _PI_WINDOW_CACHE.get(key)
        if entry is None or entry[0] != mtime:
            windows = {}
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                data = {}
            if isinstance(data, dict):
                for block in data.values():
                    models = block.get('models') if isinstance(block, dict) else None
                    for item in models or []:
                        if not isinstance(item, dict):
                            continue
                        ident = str(item.get('id') or '').lower()
                        window = _safe_int(item.get('contextWindow'))
                        if ident and window:
                            windows[ident] = window
            entry = (mtime, windows)
            _PI_WINDOW_CACHE[key] = entry
        windows = entry[1]
    return windows.get(str(model).lower())


# ------------------------------------------------------------- process discovery
_SESSION_ID = re.compile(r'--session-id[ =]([0-9a-fA-F-]{36})')
_ELECTRON_CHILD_FLAGS = (
    '--type=renderer', '--type=gpu-process', '--type=utility',
    '--type=crashpad-handler', '--squirrel-',
)
_CLAUDE_DESKTOP_PATH_TOKENS = (
    '/anthropicclaude/', '/windowsapps/claude_', '/programs/claude/',
    '/claude desktop/', '/appdata/roaming/claude/', '/appdata/local/claude/',
)
_CLAUDE_CLI_PATH_TOKENS = (
    '/.local/bin/', '/@anthropic-ai/claude-code/', '/npm/claude',
    '/volta/', '/scoop/', '/bun/', '/pnpm/', '/yarn/',
)


def _classify_claude_channel(exes):
    """Distinguish Claude Desktop (including its bundled claude-code sidecar) from standalone Claude CLI by exe path."""
    has_desktop = False
    has_cli = False
    for exe in exes or ():
        if not exe:
            continue
        norm = str(exe).replace('\\', '/').lower()
        if any(tok in norm for tok in _CLAUDE_DESKTOP_PATH_TOKENS) or _is_electron_desktop_exe(exe):
            has_desktop = True
        elif any(tok in norm for tok in _CLAUDE_CLI_PATH_TOKENS):
            has_cli = True
        else:
            has_cli = True
    if has_desktop and has_cli:
        return 'both', 'Claude', 'Desktop + CLI'
    if has_desktop:
        return 'desktop', 'Claude 桌面版', 'Desktop'
    if has_cli:
        return 'cli', 'Claude CLI', 'CLI'
    return '', 'Claude', 'Desktop + CLI'


_GENERIC_DESKTOP_PATH_TOKENS = (
    '/windowsapps/', '/programs/codex/', '/programs/openai/codex/',
    '/programs/antigravity/', '/programs/qoder/', '/programs/workbuddy',
    '/programs/zcode/', '/programs/trae cn/', '/programs/ai.opencode.desktop/',
    '/programs/cursor/', '/programs/kimi code/', '/programs/stepcode/',
    '/programs/minimax', '/programs/phanthywork/', '/google/gemini/',
    '/deepseek harness desktop/', '/piagentdesktop/', '/pi agent desktop/',
    'ollama app.exe', 'desktop.exe', 'antigravity.exe', 'qoder.exe',
    'workbuddy.exe', 'workbuddyai.exe', 'zcode.exe', 'trae cn.exe',
    'opencode.exe', 'cursor.exe', 'kimi code.exe', 'stepcode.exe',
    'minimax code.exe', 'phanthywork.exe', 'doubao.exe', 'yan agent.exe',
)
_GENERIC_CLI_PATH_TOKENS = (
    '/.local/bin/', '/npm/', '/node_modules/', '/bun/', '/pnpm/', '/yarn/',
    '/scoop/', '/volta/', '/cargo/bin/', '/resources/opencode-cli.exe',
    '/cli/bin/', 'cli.exe', 'cli.cmd', 'qodercli', 'traecli', 'dsh.cmd',
    'dsh-tui', 'agy.exe', 'mcode.exe', 'phanthy-codeo', 'ollama.exe',
)


def _classify_runtime_channel(adapter, exes):
    """Classify running process executables into desktop / cli / both / '' for any adapter."""
    if adapter.key == 'claude':
        return _classify_claude_channel(exes)
    has_desktop = False
    has_cli = False
    kind_low = str(adapter.kind or '').lower()
    for exe in exes or ():
        if not exe:
            continue
        norm = str(exe).replace('\\', '/').lower()
        # Bundled CLI binaries inside a desktop install still count as CLI if explicitly named *-cli / /cli/bin/
        if any(tok in norm for tok in ('/resources/opencode-cli.exe', '/cli/bin/', 'qodercli', 'traecli', 'dsh-tui', 'phanthy-codeo')):
            has_cli = True
        elif _is_electron_desktop_exe(exe) or any(tok in norm for tok in _GENERIC_DESKTOP_PATH_TOKENS):
            has_desktop = True
        elif any(tok in norm for tok in _GENERIC_CLI_PATH_TOKENS) or norm.endswith('.cmd'):
            has_cli = True
        elif 'desktop' in kind_low and 'cli' not in kind_low:
            has_desktop = True
        elif 'cli' in kind_low and 'desktop' not in kind_low:
            has_cli = True
        elif '/programs/' in norm or '/appdata/local/' in norm:
            has_desktop = True
        else:
            has_cli = True
    if has_desktop and has_cli:
        return 'both', adapter.label, 'Desktop + CLI'
    if has_desktop:
        return 'desktop', adapter.label, 'Desktop'
    if has_cli:
        return 'cli', adapter.label, 'CLI'
    return '', adapter.label, adapter.kind


def _pid_exe_path(pid):
    """Query full executable path for a PID on Windows via QueryFullProcessImageNameW."""
    if os.name != 'nt' or not pid:
        return None
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            size = ctypes.c_ulong(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value or None
            return None
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _is_electron_desktop_exe(exe_path):
    if not exe_path:
        return False
    try:
        parent = Path(exe_path).parent
        return ((parent / 'resources' / 'app.asar').is_file()
                or (parent / 'chrome_100_percent.pak').is_file())
    except OSError:
        return False


def _matches_process_exe(adapter, exe_path, cmdline=()):
    """Filter process matches by executable path so Desktop vs CLI sharing a filename never collide."""
    candidate = exe_path or (cmdline[0] if cmdline else '')
    if candidate:
        norm = str(candidate).replace('\\', '/').lower()
        for pat in adapter.exe_exclude:
            if pat.lower() in norm:
                return False
        if adapter.exe_include and not any(pat.lower() in norm for pat in adapter.exe_include):
            return False
        if adapter.kind == 'CLI' and exe_path and _is_electron_desktop_exe(exe_path):
            return False
    if adapter.kind == 'CLI' and cmdline:
        for arg in cmdline[1:]:
            low = str(arg).lower()
            if low.startswith(_ELECTRON_CHILD_FLAGS):
                return False
    return True


def _psutil_processes(adapters):
    try:
        import psutil
    except ImportError:
        return None
    wanted = {}
    for adapter in adapters:
        for name in adapter.process_names:
            wanted.setdefault(name.lower(), []).append(adapter)
    found = {adapter.key: {'running': False, 'pids': [], 'main_pid': None,
                           'exe': None, 'exes': [], 'started_at': None,
                           'session_ids': set()} for adapter in adapters}
    try:
        iterator = psutil.process_iter(['pid', 'name', 'cmdline', 'create_time', 'exe'])
    except Exception:
        return found
    for proc in iterator:
        try:
            info = proc.info
            name = (info.get('name') or '').lower()
            candidates = wanted.get(name)
            if not candidates:
                continue
            cmdline = info.get('cmdline') or []
            exe = info.get('exe') or _pid_exe_path(info.get('pid'))
            joined = ' '.join(cmdline)
            for adapter in candidates:
                if not _matches_process_exe(adapter, exe, cmdline):
                    continue
                entry = found[adapter.key]
                entry['running'] = True
                entry['pids'].append(info.get('pid'))
                if exe and exe not in entry['exes']:
                    entry['exes'].append(exe)
                for match in _SESSION_ID.findall(joined):
                    entry['session_ids'].add(match.lower())
                # Electron main processes for these three products are launched with
                # the executable path only; renderers, sidecars, prewarm pools and
                # MCP servers all carry extra arguments.
                is_main = len(cmdline) <= 1
                if is_main:
                    if entry['main_pid'] is None or (info.get('pid') or 0) < entry['main_pid']:
                        entry['main_pid'] = info.get('pid')
                    entry['exe'] = exe or entry['exe']
                    started = info.get('create_time')
                    if started and (entry['started_at'] is None or started < entry['started_at']):
                        entry['started_at'] = started
        except Exception:
            continue
    for entry in found.values():
        if entry['main_pid'] is None and entry['pids']:
            entry['main_pid'] = min(entry['pids'])
        if not entry['exe'] and entry['exes']:
            entry['exe'] = entry['exes'][0]
        entry['pids'].sort()
    return found


def _tasklist_processes(adapters):
    import subprocess
    found = {adapter.key: {'running': False, 'pids': [], 'main_pid': None,
                           'exe': None, 'exes': [], 'started_at': None,
                           'session_ids': set()} for adapter in adapters}
    pid_cache = {}
    for adapter in adapters:
        for name in adapter.process_names:
            key_name = name.lower()
            if key_name not in pid_cache:
                pids = []
                try:
                    result = subprocess.run(
                        ['tasklist.exe', '/FI', f'IMAGENAME eq {name}', '/FO', 'CSV', '/NH'],
                        capture_output=True, text=True, timeout=6,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    for line in (result.stdout or '').splitlines():
                        parts = [part.strip('"') for part in line.split('","')]
                        if len(parts) >= 2 and parts[1].isdigit():
                            pid = int(parts[1])
                            pids.append((pid, _pid_exe_path(pid)))
                except Exception:
                    pass
                pid_cache[key_name] = pids
            for pid, exe_path in pid_cache[key_name]:
                if not _matches_process_exe(adapter, exe_path):
                    continue
                entry = found[adapter.key]
                entry['running'] = True
                entry['pids'].append(pid)
                if exe_path:
                    if exe_path not in entry['exes']:
                        entry['exes'].append(exe_path)
                    if not entry['exe']:
                        entry['exe'] = exe_path
        entry = found[adapter.key]
        if entry['pids']:
            entry['pids'].sort()
            entry['main_pid'] = entry['pids'][0]
    return found


def discover_processes(adapters=ADAPTERS):
    """Return per-adapter process facts; never raises."""
    result = _psutil_processes(adapters)
    if result is None:
        result = _tasklist_processes(adapters)
    return result


# ------------------------------------------------------------------ session scan
def _derive_glob_identity(path, base):
    name = path.name
    low = name.lower()
    if low == 'transcript.jsonl':
        # brain/<conv-id>/.system_generated/logs/transcript.jsonl
        try:
            rel = path.relative_to(base).parts
            if rel:
                return rel[0].lower(), rel[0]
        except ValueError:
            pass
    if low.endswith('.jsonl.zstd'):
        # sessions/<proj>/<session-id>/session.v4.jsonl.zstd
        parent = path.parent.name.lower()
        grand = path.parent.parent.name if path.parent.parent != base else ''
        return parent or low[:-11], grand or parent
    stem = low[:-6] if low.endswith('.jsonl') else path.stem.lower()
    if stem.startswith('model-io-'):
        stem = stem[len('model-io-'):]
    elif stem.startswith('rollout-'):
        m = re.search(r'([0-9a-f]{8}-[0-9a-f-]{27})$', stem)
        if m:
            stem = m.group(1)
    proj = path.parent.name if path.parent != base else ''
    return stem, proj


def scan_sessions(root, window_seconds=DEFAULT_SESSION_WINDOW,
                  limit=DEFAULT_SESSIONS_PER_ADAPTER, active_ids=(),
                  subdir='projects', id_sep='', session_glob='',
                  recent_ids=()):
    """Newest session journals under ``<root>/<subdir>``."""
    projects = Path(root) / subdir if subdir else Path(root)
    if not projects.is_dir():
        return []
    now = time.time()
    active = {str(value).lower() for value in active_ids if value}
    recent = {str(value).lower() for value in recent_ids if value}
    rows = []
    if session_glob:
        try:
            matches = list(projects.glob(session_glob))
        except OSError:
            return []
        for path in matches:
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            session_id, project_name = _derive_glob_identity(path, projects)
            if id_sep and id_sep in session_id:
                session_id = session_id.rsplit(id_sep, 1)[-1]
            is_active = session_id in active
            if not is_active and session_id not in recent and now - stat.st_mtime > window_seconds:
                continue
            rows.append({
                'path': path,
                'project': project_name,
                'session_id': session_id,
                'mtime': stat.st_mtime,
                'size': stat.st_size,
                'active': is_active,
            })
    else:
        try:
            project_dirs = list(os.scandir(projects))
        except OSError:
            return []
        for project in project_dirs:
            try:
                if not project.is_dir():
                    continue
                for entry in os.scandir(project.path):
                    if not entry.name.endswith('.jsonl'):
                        continue
                    try:
                        stat = entry.stat()
                    except OSError:
                        continue
                    session_id = entry.name[:-6].lower()
                    if id_sep and id_sep in session_id:
                        session_id = session_id.rsplit(id_sep, 1)[-1]
                    is_active = session_id in active
                    if not is_active and session_id not in recent and now - stat.st_mtime > window_seconds:
                        continue
                    rows.append({
                        'path': Path(entry.path),
                        'project': project.name,
                        'session_id': session_id,
                        'mtime': stat.st_mtime,
                        'size': stat.st_size,
                        'active': is_active,
                    })
            except OSError:
                continue
    rows.sort(key=lambda row: (row['active'], row['mtime']), reverse=True)
    if limit:
        keep_active = [row for row in rows if row['active']]
        rest = [row for row in rows if not row['active']]
        rows = keep_active + rest[:max(0, limit - len(keep_active))]
    return rows


# ------------------------------------------------------------------- state model
class SessionState:
    """One session journal, normalized into a UI-ready snapshot."""

    def __init__(self, adapter, path, project='', session_id=''):
        self.adapter = adapter
        self.path = Path(path)
        self.project = project
        self.session_id = (session_id or self.path.stem).lower()
        self.cwd = ''
        self.title = ''
        self.model = ''
        self.request_model = ''
        self.effort = ''
        self.context_window = None
        self.live_params = {}
        self.turns = 0
        self.prompts = 0
        self.errors = 0
        self.tool_failures = 0
        self.tool_successes = 0
        self.api_errors = 0
        self.malformed = 0
        self.tools = deque(maxlen=600)
        self.events = deque(maxlen=220)
        self.usage_history = deque(maxlen=400)
        # Per-request model generation speed: output tokens divided by the
        # wall time of that request group (first event after the previous
        # request/tool result -> usage stamp).  Kept apart from
        # ``usage_history`` so session throughput and model speed never mix.
        self.generation_history = deque(maxlen=200)
        self._step_key = None
        self._step_boundary = None
        self._prev_event_ts = None
        self._codex_req_start = None
        self._codex_last_usage_sig = None
        self._codex_pending_tur = None
        self._codex_last_tc_delta = None
        self._agy_pending_tools = deque()
        self._agy_last_gen = None
        self._agy_saw_completed_at = False
        self._claude_req_starts = {}
        self._last_model_for_window = ''
        self._explicit_context_window = False
        # True between a tool result / user turn and the next model output
        # event: the model is generating even though the journal is silent.
        self.generating = False
        self.generating_from = None
        self.tool_counts = Counter()
        self.category_counts = Counter()
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_tokens = 0
        self.cache_observed = False
        self.last_input_tokens = 0
        self.last_usage_input_tokens = 0
        self.last_cached_tokens = None
        self.context_ratio = None
        self.credits = 0.0
        self.credits_seen = False
        self.first_ts = None
        self.last_ts = None
        self.last_kind = ''
        self.last_tool = ''
        self.last_error_ts = None
        self.last_error_text = ''
        self._pending = {}
        self._usage_keys = set()
        self._window_checked = False
        self._seq = 0
        self._offset = 0
        self._buffer = b''
        self._skip_partial = False
        self.mtime = 0.0
        self.size = 0
        self.ingested_lines = 0

    # -------------------------------------------------------------- ingestion
    def reset(self):
        self.__init__(self.adapter, self.path, self.project, self.session_id)

    def read_new(self):
        try:
            stat = self.path.stat()
        except OSError:
            return 0
        if str(self.path).lower().endswith('.zstd'):
            if stat.st_mtime == self.mtime and stat.st_size == self.size and self.ingested_lines > 0:
                return 0
            try:
                from compression import zstd
                raw_bytes = zstd.decompress(self.path.read_bytes())
            except Exception:
                self.mtime = stat.st_mtime
                self.size = stat.st_size
                return 0
            self.reset()
            self.mtime = stat.st_mtime
            self.size = stat.st_size
            count = 0
            for raw in raw_bytes.splitlines():
                if not raw.strip() or len(raw) > MAX_LINE_BYTES:
                    continue
                try:
                    event = json.loads(raw.decode('utf-8', 'replace'))
                except (ValueError, UnicodeDecodeError):
                    self.malformed += 1
                    continue
                if isinstance(event, dict):
                    self.consume(event, stat.st_mtime)
                    count += 1
            self.ingested_lines = count
            return count
        if stat.st_size < self._offset:  # truncated or rewritten
            self.reset()
        self.mtime = stat.st_mtime
        self.size = stat.st_size
        if self._offset == 0 and stat.st_size > INITIAL_READ_BYTES:
            self._offset = stat.st_size - INITIAL_READ_BYTES
            self._skip_partial = True
        try:
            with self.path.open('rb') as handle:
                handle.seek(self._offset)
                chunk = handle.read()
        except OSError:
            return 0
        self._offset += len(chunk)
        data = self._buffer + chunk
        lines = data.split(b'\n')
        self._buffer = lines.pop() if lines else b''
        if self._skip_partial and lines:
            lines.pop(0)
            self._skip_partial = False
        count = 0
        for raw in lines:
            if not raw.strip():
                continue
            if len(raw) > MAX_LINE_BYTES:
                self.malformed += 1
                continue
            try:
                event = json.loads(raw.decode('utf-8', 'replace'))
            except (ValueError, UnicodeDecodeError):
                self.malformed += 1
                continue
            if isinstance(event, dict):
                self.consume(event, stat.st_mtime)
                count += 1
        self.ingested_lines += count
        return count

    def consume(self, event, file_mtime):
        kind = event.get('type')
        ts = None
        for key in ('timestamp', 'ts', 'time', 'created_at', 'completedAt', 'startedAt'):
            ts = to_epoch(event.get(key))
            if ts:
                break
        if ts is None:
            ts = self.last_ts or file_mtime
        if self.first_ts is None:
            self.first_ts = ts
        self.last_ts = max(self.last_ts or ts, ts)
        step_key = self._request_key(event)
        if step_key and step_key != self._step_key:
            # First event of a new model request: the previous event (tool
            # result or user turn) is the request's wall-clock start.  If the
            # new step shares the same timestamp, collapse the boundary to ts so
            # it never inherits an older step's timestamp.
            if self._prev_event_ts is not None:
                self._step_boundary = self._prev_event_ts if ts > self._prev_event_ts else ts
            self._step_key = step_key
        self._prev_event_ts = ts
        session_id = event.get('sessionId')
        if session_id and not self.session_id:
            self.session_id = str(session_id).lower()
        cwd = event.get('cwd')
        if cwd:
            self.cwd = str(cwd)
        akey = self.adapter.key
        if akey == 'qoder':
            self._consume_qoder(kind, event, ts)
        elif akey == 'pi':
            self._consume_pi(kind, event, ts)
        elif akey == 'codex':
            self._consume_codex(kind, event, ts)
        elif akey == 'claude':
            self._consume_claude(kind, event, ts)
        elif akey == 'antigravity':
            self._consume_antigravity(kind, event, ts)
        elif akey == 'zcode':
            self._consume_zcode(kind, event, ts)
        elif akey == 'dsh':
            self._consume_dsh(kind, event, ts)
        elif akey in ('workbuddy', 'workbuddy-ai', 'codebuddy', 'trae-cn', 'ollama'):
            self._consume_workbuddy(kind, event, ts)
        else:
            self._consume_generic(kind, event, ts)
        self._note_generation(kind, event, ts)

    def _request_key(self, event):
        """Group the events that one model request produced."""
        provider = event.get('providerData')
        if isinstance(provider, dict) and provider.get('messageId'):
            return str(provider['messageId'])
        akey = self.adapter.key
        if akey == 'qoder':
            return str(event.get('uuid') or event.get('responseGroupId') or '')
        if akey == 'antigravity':
            idx = event.get('step_index')
            return f'agy:{idx}' if idx is not None else ''
        if akey == 'dsh':
            data = event.get('data') if isinstance(event.get('data'), dict) else {}
            if data.get('turn') is not None and data.get('step') is not None:
                return f"dsh:{data.get('turn')}:{data.get('step')}"
            return f"dsh:{event.get('seq') or ''}"
        if akey == 'claude':
            if event.get('type') == 'api-request' and event.get('id'):
                return str(event['id'])
            if event.get('requestRef'):
                return str(event['requestRef'])
        return str(event.get('id') or event.get('uuid') or '')

    def _generation_seconds(self, ts):
        """Wall time of the request that just reported usage.

        The journal stamps events when they are written, so the step start is
        the last event of the previous step (usually a tool result or the
        user turn).  Gaps past ``MAX_GENERATION_SECONDS`` are rejected rather
        than reported as a very slow model.
        """
        if self._step_boundary is None or ts is None:
            return None
        span = float(ts) - float(self._step_boundary)
        if span < 0.05 or span > MAX_GENERATION_SECONDS:
            return None
        return span

    def _mark_generating(self, ts):
        if not self.generating:
            self.generating = True
            self.generating_from = ts

    def _note_generation(self, kind, event, ts):
        """Track whether the agent is mid-generation.

        Journals only write when a step closes, so between a tool result and
        the next ``reasoning``/``function_call`` the model is working with no
        new bytes on disk.  Remembering that window lets the dashboard tick a
        live counter instead of pretending the number is frozen by itself.
        """
        if self.adapter.key == 'qoder':
            if kind == 'assistant':
                self.generating = False
            elif kind == 'user':
                parts = (event.get('message') or {}).get('content')
                results = isinstance(parts, list) and any(
                    isinstance(part, dict) and part.get('type') == 'tool_result'
                    for part in parts)
                human = ((event.get('origin') or {}).get('kind') == 'human'
                         or bool(event.get('humanInput')))
                if results or human:
                    self._mark_generating(ts)
            return
        if self.adapter.key in ('pi', 'codex', 'claude', 'antigravity', 'zcode', 'dsh', 'opencode', 'trae-cn', 'ollama') or self.adapter.key not in _BUILTIN_ADAPTER_KEYS:
            return
        if kind in ('reasoning', 'function_call'):
            self.generating = False
        elif kind == 'function_call_result':
            self._mark_generating(ts)
        elif kind == 'message':
            provider = event.get('providerData') or {}
            if event.get('role') == 'assistant':
                self.generating = False
            elif event.get('role') == 'user' and provider.get('startsNewUserRequest'):
                self._mark_generating(ts)

    # --------------------------------------------------------------- Qoder
    def _consume_qoder(self, kind, event, ts):
        if kind == 'runtime-config':
            self.model = event.get('model') or self.model
            self._set_request_model(event.get('model'))
            self.effort = event.get('reasoningEffort') or self.effort
            window = _safe_int(event.get('contextWindow'))
            if window:
                self.context_window = window
                self._explicit_context_window = True
            if event.get('maxOutputTokens'):
                self.live_params['max_output_tokens'] = _safe_int(event.get('maxOutputTokens'))
            if event.get('temperature') is not None:
                self.live_params['temperature'] = event.get('temperature')
            if event.get('topP') is not None:
                self.live_params['top_p'] = event.get('topP')
            return
        if kind == 'last-prompt':
            text = prompt_title(event.get('lastPrompt'))
            if text and not self.title:
                self.title = text
            return
        if kind == 'user':
            message = event.get('message') or {}
            content = message.get('content')
            parts = content if isinstance(content, list) else []
            results = [part for part in parts
                       if isinstance(part, dict) and part.get('type') == 'tool_result']
            if results:
                for part in results:
                    ident = part.get('tool_use_id') or part.get('tool_use')
                    failed = part.get('is_error') is True
                    self._end_tool(ident, ts, 'error' if failed else 'success',
                                   text_chars(part.get('content')),
                                   error_text=preview(part.get('content'), 200) if failed else '')
                return
            text = ''
            for part in parts:
                if isinstance(part, dict) and part.get('type') == 'text':
                    text += part.get('text') or ''
            human = (event.get('origin') or {}).get('kind') == 'human' or bool(event.get('humanInput'))
            if human:
                self.prompts += 1
                self.turns += 1
                if text:
                    if not self.title:
                        self.title = prompt_title(text)
                    self._event('prompt', ts, text=preview(text, 200))
            return
        if kind == 'assistant':
            message = event.get('message') or {}
            if message.get('model'):
                self.model = message.get('model')
            usage = message.get('usage') or {}
            if usage:
                self.cache_observed |= usage.get('cache_read_input_tokens') is not None
                ident = usage.get('request_id') or event.get('uuid')
                self._add_usage(
                    ident, _safe_int(usage.get('input_tokens')),
                    _safe_int(usage.get('output_tokens')),
                    _safe_int(usage.get('cache_read_input_tokens')),
                    None, ts,
                    ratio=usage.get('context_usage_ratio'))
            for part in message.get('content') or []:
                if not isinstance(part, dict):
                    continue
                part_type = part.get('type')
                if part_type == 'text':
                    text = part.get('text') or ''
                    if text.strip():
                        self._event('response', ts, text=preview(text, 200))
                elif part_type in ('thinking', 'reasoning'):
                    text = part.get('thinking') or part.get('text') or ''
                    if text:
                        self._event('reasoning', ts, text=preview(text, 120))
                elif part_type in ('tool_use', 'toolCall'):
                    ident = part.get('id') or part.get('tool_use_id')
                    self._start_tool(ident, part.get('name'),
                                     tool_detail(part.get('input')), ts)
            return
        if kind == 'system' and event.get('subtype') in ('error', 'api_error'):
            text = preview(event.get('error') or event.get('message'), 200)
            self.errors += 1
            self.api_errors += 1
            self.last_error_ts = ts
            self.last_error_text = text
            self._event('error', ts, text=text)

    # ----------------------------------------------------------- WorkBuddy
    def _consume_workbuddy(self, kind, event, ts):
        if kind == 'ai-title':
            title = preview(event.get('aiTitle'), 100)
            if title:
                self.title = title
            return
        if kind == 'session-meta':
            meta = event.get('meta')
            if isinstance(meta, dict) and meta.get('cwd'):
                self.cwd = str(meta['cwd'])
            win = _safe_int(event.get('contextWindow'))
            if win:
                self.context_window = win
                self._explicit_context_window = True
            return
        if kind == 'message':
            role = event.get('role')
            provider = event.get('providerData') or {}
            if provider.get('model'):
                self.model = provider.get('model')
            content = event.get('content')
            parts = content if isinstance(content, list) else []
            if role == 'user':
                starts = provider.get('startsNewUserRequest') is True
                text = ''.join(part.get('text') or '' for part in parts
                               if isinstance(part, dict)
                               and part.get('type') in ('input_text', 'text'))
                if starts:
                    self.prompts += 1
                    self.turns += 1
                    clean = text
                    if '<system-reminder' in clean:
                        clean = clean.split('</system-reminder>')[-1]
                    if clean.strip():
                        self._event('prompt', ts, text=preview(clean, 200))
                        if not self.title:
                            self.title = prompt_title(clean)
                return
            if role == 'assistant':
                text = ''.join(part.get('text') or '' for part in parts
                               if isinstance(part, dict)
                               and part.get('type') in ('output_text', 'text'))
                if text.strip():
                    self._event('response', ts, text=preview(text, 200))
                usage = event.get('usage') or provider.get('rawUsage') or {}
                if usage:
                    self.cache_observed |= (usage.get('prompt_tokens_details') or {}).get('cached_tokens') is not None
                    self._add_usage(
                        provider.get('messageId') or provider.get('conversationRequestId'),
                        _safe_int(usage.get('prompt_tokens') or usage.get('input_tokens')
                                  or usage.get('inputTokens')),
                        _safe_int(usage.get('completion_tokens') or usage.get('output_tokens')
                                  or usage.get('outputTokens')),
                        _safe_int((usage.get('prompt_tokens_details') or {}).get('cached_tokens')),
                        usage.get('credit'), ts)
            return
        if kind == 'reasoning':
            raw = event.get('rawContent')
            text = ''
            if isinstance(raw, list):
                text = ''.join(part.get('text') or '' for part in raw
                               if isinstance(part, dict))
            elif isinstance(raw, str):
                text = raw
            if text:
                self._event('reasoning', ts, text=preview(text, 120))
            return
        if kind == 'function_call':
            provider = event.get('providerData') or {}
            if provider.get('model'):
                self.model = provider.get('model')
            name = event.get('name')
            arguments = event.get('arguments')
            detail = provider.get('argumentsDisplayText') or tool_detail(arguments)
            self._start_tool(event.get('callId'), name, preview(detail, 180), ts)
            raw_usage = provider.get('rawUsage') or {}
            if raw_usage:
                self.cache_observed |= (
                    (raw_usage.get('prompt_tokens_details') or {}).get('cached_tokens') is not None
                    or raw_usage.get('prompt_cache_hit_tokens') is not None
                )
                cached = _safe_int((raw_usage.get('prompt_tokens_details') or {}).get('cached_tokens'))
                cached = cached or _safe_int(raw_usage.get('prompt_cache_hit_tokens'))
                usage_key = provider.get('messageId')
                if not usage_key:
                    if provider.get('conversationRequestId'):
                        usage_key = (f"{provider.get('conversationRequestId')}:"
                                     f"{provider.get('stepSeq')}")
                    else:
                        usage_key = event.get('callId')
                self._add_usage(
                    usage_key,
                    _safe_int(raw_usage.get('prompt_tokens')),
                    _safe_int(raw_usage.get('completion_tokens')),
                    cached, raw_usage.get('credit'), ts)
            return
        if kind == 'function_call_result':
            status = str(event.get('status') or '').lower()
            failed = status in ('failed', 'error', 'cancelled', 'timeout')
            self._end_tool(event.get('callId'), ts,
                           'error' if failed else 'success',
                           text_chars(event.get('output')),
                           error_text=preview(event.get('output'), 200) if failed else '')
            return
        if kind in ('error', 'api_error'):
            text = preview(event.get('message') or event.get('error'), 200)
            self.errors += 1
            self.api_errors += 1
            self.last_error_ts = ts
            self.last_error_text = text
            self._event('error', ts, text=text)

    # ------------------------------------------------- Generic / Auto-discovered
    def _consume_generic(self, kind, event, ts):
        """Best-effort parser for any discovered or manifest-defined agent JSONL."""
        msg = event.get('message') if isinstance(event.get('message'), dict) else None
        data = event.get('data') if isinstance(event.get('data'), dict) else {}
        model = (event.get('model') or (msg or {}).get('model') or data.get('model'))
        if isinstance(model, dict):
            model = model.get('id') or model.get('modelId') or model.get('name')
        if model:
            self.model = str(model)
            self._set_request_model(model)
        role = str(event.get('role') or (msg or {}).get('role') or '').lower()
        kind_low = str(kind or '').lower()

        def _extract_text(obj):
            if isinstance(obj, str):
                return obj
            if isinstance(obj, list):
                parts = []
                for p in obj:
                    if isinstance(p, str):
                        parts.append(p)
                    elif isinstance(p, dict) and p.get('type') in ('text', 'output_text', 'input_text', None):
                        t = p.get('text') or p.get('content')
                        if isinstance(t, str):
                            parts.append(t)
                return '\n'.join(x for x in parts if x)
            if isinstance(obj, dict):
                return _extract_text(obj.get('text') or obj.get('content') or '')
            return ''

        if role == 'user' or kind_low in ('user', 'prompt', 'user_message'):
            text = _extract_text((msg or event).get('content') or event.get('text') or event.get('prompt'))
            if text.strip():
                self.prompts += 1
                self.turns += 1
                self._event('prompt', ts, text=preview(text, 200))
                if not self.title:
                    self.title = prompt_title(text)
                self._mark_generating(ts)
            return

        if kind_low in ('tool_use', 'tool_call', 'function_call', 'tool_execution_start'):
            name = event.get('name') or event.get('tool') or data.get('name') or 'tool'
            ident = event.get('id') or event.get('call_id') or event.get('callId') or f'gen-{self._seq}'
            args = event.get('input') or event.get('arguments') or event.get('args') or data.get('input')
            self._start_tool(ident, name, tool_detail(args), ts)
            return

        if kind_low in ('tool_result', 'function_call_result', 'tool_execution_end'):
            ident = event.get('tool_use_id') or event.get('call_id') or event.get('callId') or event.get('id')
            failed = bool(event.get('is_error') or str(event.get('status') or '').lower() in ('error', 'failed'))
            out = event.get('output') or event.get('content') or event.get('result')
            self._end_tool(ident, ts, 'error' if failed else 'success', text_chars(out),
                           error_text=preview(out, 200) if failed else '')
            return

        if kind_low in ('error', 'api_error') or event.get('is_error'):
            text = preview(event.get('error') or event.get('message') or '异常', 200)
            self.errors += 1
            self.api_errors += 1
            self.last_error_ts = ts
            self.last_error_text = text
            self.generating = False
            self._event('error', ts, text=text)
            return

        usage = event.get('usage') or (msg or {}).get('usage') or data.get('usage')
        if isinstance(usage, dict) and usage:
            in_tok = _safe_int(usage.get('input_tokens') or usage.get('prompt_tokens') or usage.get('inputTokens'))
            out_tok = _safe_int(usage.get('output_tokens') or usage.get('completion_tokens') or usage.get('outputTokens'))
            cached = _safe_int(usage.get('cache_read_input_tokens') or usage.get('cached_tokens') or usage.get('cacheReadTokens'))
            if in_tok or out_tok:
                self.generating = False
                self._add_usage(event.get('id') or event.get('request_id') or f'gen-{self._seq}',
                                in_tok, out_tok, cached, usage.get('cost'), ts)

        if role == 'assistant' or kind_low in ('assistant', 'result', 'response', 'message_end'):
            self.generating = False
            content = (msg or event).get('content') or event.get('result') or event.get('text')
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get('type') in ('tool_use', 'tool_call'):
                        self._start_tool(part.get('id') or f'gen-{self._seq}',
                                         part.get('name') or 'tool',
                                         tool_detail(part.get('input') or part.get('arguments')), ts)
            for tc in (msg or event).get('tool_calls') or ():
                if isinstance(tc, dict):
                    fn = tc.get('function') if isinstance(tc.get('function'), dict) else tc
                    self._start_tool(tc.get('id') or f'gen-{self._seq}',
                                     fn.get('name') or 'tool',
                                     tool_detail(fn.get('arguments') or fn.get('args')), ts)
            text = _extract_text(content)
            if text.strip():
                self._event('response', ts, text=preview(text, 200))

    # ------------------------------------------------------------------ Pi
    def _consume_pi(self, kind, event, ts):
        if kind == 'session':
            cwd = event.get('cwd')
            if cwd:
                self.cwd = str(cwd)
                # The journal folder name is a lossy slug of the cwd; the
                # header carries the real path.
                self.project = self.cwd
            return
        if kind == 'session_info':
            name = preview(event.get('name'), 100)
            if name:
                self.title = name
            return
        if kind == 'model_change':
            model = event.get('modelId') or event.get('model')
            if model:
                self.model = str(model)
                self._set_request_model(model)
            if event.get('provider'):
                self.live_params['provider'] = str(event['provider'])
            return
        if kind == 'thinking_level_change':
            level = event.get('thinkingLevel')
            if level:
                self.effort = str(level)
                self.live_params['thinking_mode'] = 'disabled' if str(level).lower() in ('none', 'off') else 'enabled'
            return
        if kind != 'message':
            return
        message = event.get('message') or {}
        role = message.get('role')
        parts = message.get('content') if isinstance(message.get('content'), list) else []
        if role == 'user':
            text = ''.join(part.get('text') or '' for part in parts
                           if isinstance(part, dict) and part.get('type') == 'text')
            if text.strip():
                self.prompts += 1
                self.turns += 1
                self._event('prompt', ts, text=preview(text, 200))
                if not self.title:
                    self.title = prompt_title(text)
            return
        if role == 'assistant':
            if message.get('model'):
                self.model = str(message.get('model'))
            if message.get('thinkingLevel'):
                self.effort = str(message.get('thinkingLevel'))
            if self.context_window is None and not self._window_checked:
                self._window_checked = True
                self.context_window = pi_model_window(self.adapter.data_root,
                                                      self.model)
            usage = message.get('usage') or {}
            if usage:
                # Pi reports non-cached input separately from cache reads and
                # writes; the full prompt is their sum.
                self.cache_observed |= usage.get('cacheRead') is not None
                cached = _safe_int(usage.get('cacheRead'))
                prompt = (_safe_int(usage.get('input')) + cached
                          + _safe_int(usage.get('cacheWrite')))
                self._add_usage(
                    message.get('responseId') or event.get('id'),
                    prompt, _safe_int(usage.get('output')), cached, None, ts)
            for part in parts:
                if not isinstance(part, dict):
                    continue
                part_type = part.get('type')
                if part_type == 'text':
                    text = part.get('text') or ''
                    if text.strip():
                        self._event('response', ts, text=preview(text, 200))
                elif part_type in ('thinking', 'reasoning'):
                    text = part.get('thinking') or part.get('text') or ''
                    if text:
                        self._event('reasoning', ts, text=preview(text, 120))
                elif part_type == 'toolCall':
                    self._start_tool(part.get('id'), part.get('name'),
                                     tool_detail(part.get('arguments')), ts)
            if message.get('stopReason') == 'error':
                text = preview(message.get('errorMessage') or '模型请求失败', 200)
                self.errors += 1
                self.api_errors += 1
                self.last_error_ts = ts
                self.last_error_text = text
                self._event('error', ts, text=text)
            return
        if role == 'toolResult':
            failed = message.get('isError') is True
            self._end_tool(message.get('toolCallId'), ts,
                           'error' if failed else 'success',
                           text_chars(parts),
                           error_text=preview(parts, 200) if failed else '')

    # --------------------------------------------------------------- Codex
    @staticmethod
    def _extract_codex_user_prompt(text):
        """Return actual user prompt text, skipping Codex injected instruction/context wrappers."""
        raw = str(text or '').lstrip()
        if not raw:
            return ''
        if '## My request:' in raw:
            req = raw.split('## My request:', 1)[1].strip()
            if req:
                return req
        injected_prefixes = (
            '# AGENTS.md instructions',
            '# Files mentioned by the user:',
            '# Files pasted by the user:',
            '<environment_context>',
            '<permissions instructions>',
            '<collaboration_mode>',
            '<skill>',
            '<user_instructions>',
            '<external_codex_apps_open_page>',
            '<turn_aborted>',
        )
        for prefix in injected_prefixes:
            if raw.startswith(prefix):
                return ''
        return raw

    def _consume_codex(self, kind, event, ts):
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        if kind == 'session_meta':
            if payload.get('session_id') or payload.get('id'):
                self.session_id = str(payload.get('session_id') or payload.get('id')).lower()
            if payload.get('cwd'):
                self.cwd = str(payload['cwd'])
            if payload.get('model_provider'):
                self.live_params['provider'] = str(payload['model_provider'])
            self.live_params.setdefault('protocol', 'OpenAI Responses')
            return
        if kind == 'turn_context':
            if payload.get('cwd'):
                self.cwd = str(payload['cwd'])
            if payload.get('model'):
                self.model = str(payload['model'])
                self._set_request_model(payload['model'])
            collab = payload.get('collaboration_mode') if isinstance(payload.get('collaboration_mode'), dict) else {}
            cset = collab.get('settings') if isinstance(collab.get('settings'), dict) else {}
            if cset.get('model'):
                self._set_request_model(cset['model'])
                if not self.model:
                    self.model = str(cset['model'])
            eff = payload.get('effort') or cset.get('reasoning_effort')
            if eff:
                self.effort = str(eff)
            if payload.get('approval_policy'):
                self.live_params['approval'] = str(payload['approval_policy'])
            sb = payload.get('sandbox_policy')
            if isinstance(sb, dict) and sb.get('type'):
                self.live_params['sandbox'] = str(sb['type'])
            if collab.get('mode'):
                self.live_params['collaboration_mode'] = str(collab['mode'])
            if self._codex_req_start is None:
                self._codex_req_start = ts
            return
        if kind == 'token_usage_record':
            usage = payload.get('usage') if isinstance(payload.get('usage'), dict) else {}
            if usage:
                in_tok = _safe_int(usage.get('input_tokens'))
                out_tok = _safe_int(usage.get('output_tokens'))
                self.cache_observed |= usage.get('cached_input_tokens') is not None
                cached_tok = _safe_int(usage.get('cached_input_tokens'))
                gen_s = (ts - self._codex_req_start) if self._codex_req_start is not None else None
                self._codex_req_start = None
                if self._codex_last_tc_delta == (in_tok, out_tok):
                    self._codex_last_tc_delta = None
                    return
                self._codex_last_tc_delta = None
                self._codex_pending_tur = (in_tok, out_tok)
                self._codex_last_usage_sig = (in_tok, out_tok, ts)
                ident = payload.get('response_id') or f"codex-tur:{event.get('ordinal') or self._seq}"
                self._add_usage(ident, in_tok, out_tok, cached_tok, None, ts,
                                generation_override=gen_s)
            return
        if kind == 'event_msg':
            ptype = payload.get('type')
            if ptype == 'task_started':
                win = _safe_int(payload.get('model_context_window'))
                if win:
                    self.context_window = win
                    self._explicit_context_window = True
                self.turns += 1
                self.prompts += 1
                self._codex_req_start = ts
                self._mark_generating(ts)
            elif ptype == 'token_count':
                info = payload.get('info') if isinstance(payload.get('info'), dict) else {}
                win = _safe_int(info.get('model_context_window'))
                if win:
                    self.context_window = win
                    self._explicit_context_window = True
                total_u = info.get('total_token_usage') if isinstance(info.get('total_token_usage'), dict) else {}
                last_u = info.get('last_token_usage') if isinstance(info.get('last_token_usage'), dict) else {}
                has_total = bool(total_u and ('input_tokens' in total_u or 'output_tokens' in total_u))
                if last_u:
                    in_tok = _safe_int(last_u.get('input_tokens'))
                    out_tok = _safe_int(last_u.get('output_tokens'))
                    self.cache_observed |= last_u.get('cached_input_tokens') is not None
                    cached_tok = _safe_int(last_u.get('cached_input_tokens'))
                    if in_tok:
                        self.last_input_tokens = max(0, in_tok)
                    if has_total:
                        tot_in = _safe_int(total_u.get('input_tokens'))
                        tot_out = _safe_int(total_u.get('output_tokens'))
                        self.cache_observed |= total_u.get('cached_input_tokens') is not None
                        tot_cached = _safe_int(total_u.get('cached_input_tokens'))
                        if tot_in <= self.input_tokens and tot_out <= self.output_tokens:
                            if self._codex_pending_tur == (in_tok, out_tok):
                                self._codex_pending_tur = None
                            return
                        add_in = max(0, tot_in - self.input_tokens)
                        add_out = max(0, tot_out - self.output_tokens)
                        add_cached = max(0, tot_cached - self.cached_tokens)
                        self._codex_pending_tur = None
                        self._codex_last_tc_delta = (add_in, add_out)
                        gen_s = (ts - self._codex_req_start) if self._codex_req_start is not None else None
                        self._codex_req_start = None
                        self._add_usage(
                            f"codex:{event.get('ordinal') or self._seq}",
                            add_in, add_out, add_cached, None, ts,
                            generation_override=gen_s,
                            last_input_override=in_tok,
                            last_cached_override=cached_tok)
                    elif self._codex_pending_tur == (in_tok, out_tok):
                        self._codex_pending_tur = None
                    else:
                        gen_s = (ts - self._codex_req_start) if self._codex_req_start is not None else None
                        self._codex_req_start = None
                        self._add_usage(
                            f"codex:{event.get('ordinal') or self._seq}",
                            in_tok, out_tok, cached_tok, None, ts,
                            generation_override=gen_s)
            elif ptype == 'user_message':
                msg = str(payload.get('message') or '').strip()
                if msg:
                    if not self.title:
                        self.title = prompt_title(msg)
                    self._codex_req_start = ts
                    self._event('prompt', ts, text=preview(msg, 200))
            elif ptype == 'task_complete':
                self.generating = False
                self._codex_req_start = None
                msg = payload.get('last_agent_message')
                if msg:
                    self._event('response', ts, text=preview(msg, 200))
            elif ptype == 'turn_aborted':
                self.generating = False
                self._codex_req_start = None
                for ident in list(self._pending.keys()):
                    self._end_tool(ident, ts, 'error', 0)
                reason = payload.get('reason') or 'interrupted'
                self._event('error', ts, text=f'轮次中断: {reason}')
            return
        if kind == 'response_item':
            ptype = payload.get('type')
            if ptype == 'message':
                role = payload.get('role')
                parts = payload.get('content') if isinstance(payload.get('content'), list) else []
                text = ''.join(p.get('text') or '' for p in parts if isinstance(p, dict))
                if role == 'user' and text.strip():
                    user_prompt = self._extract_codex_user_prompt(text)
                    if user_prompt:
                        if not self.title:
                            self.title = prompt_title(user_prompt)
                        self._codex_req_start = ts
                        self._event('prompt', ts, text=preview(user_prompt, 200))
                elif role == 'assistant' and text.strip():
                    self.generating = False
                    self._event('response', ts, text=preview(text, 200))
            elif ptype in ('function_call', 'custom_tool_call'):
                self.generating = False
                raw_args = payload.get('input') or payload.get('arguments')
                detail = tool_detail(raw_args)
                self._start_tool(payload.get('call_id') or payload.get('id'),
                                 payload.get('name') or 'tool',
                                 detail, ts, fingerprint=_tool_fingerprint(raw_args, detail))
            elif ptype in ('function_call_output', 'custom_tool_call_output'):
                out = payload.get('output')
                text = preview(out, 200)
                failed = 'error' in text.lower() and ('exit code' in text.lower() or 'traceback' in text.lower())
                self._end_tool(payload.get('call_id') or payload.get('id'), ts,
                               'error' if failed else 'success', text_chars(out),
                               error_text=text if failed else '')
                self._codex_req_start = ts
                self._mark_generating(ts)
            elif ptype == 'reasoning':
                self.generating = False
                summ = payload.get('summary')
                if isinstance(summ, list):
                    summ_text = ' '.join(
                        str(item.get('text') or '')
                        for item in summ if isinstance(item, dict) and item.get('text')
                    ).strip()
                else:
                    summ_text = summ
                if summ_text:
                    self._event('reasoning', ts, text=preview(summ_text, 120))

    # -------------------------------------------------------------- Claude CLI
    def _consume_claude(self, kind, event, ts):
        if kind == 'api-request':
            req_id = event.get('id')
            if req_id:
                self._claude_req_starts[str(req_id)] = ts
            params = event.get('params') if isinstance(event.get('params'), dict) else {}
            if params.get('model'):
                self.model = str(params['model'])
                self._set_request_model(params['model'])
            if params.get('max_tokens'):
                self.live_params['max_output_tokens'] = _safe_int(params['max_tokens'])
            thinking = params.get('thinking')
            if isinstance(thinking, dict) and thinking.get('type'):
                self.live_params['thinking_mode'] = str(thinking['type'])
            out_cfg = params.get('output_config')
            if isinstance(out_cfg, dict) and out_cfg.get('effort'):
                self.effort = str(out_cfg['effort'])
            if params.get('temperature') is not None:
                self.live_params['temperature'] = params['temperature']
            if params.get('top_p') is not None:
                self.live_params['top_p'] = params['top_p']
            self.live_params.setdefault('protocol', 'Anthropic Messages')
            self._mark_generating(ts)
            return
        if kind == 'last-prompt':
            text = prompt_title(event.get('lastPrompt'))
            if text and not self.title:
                self.title = text
            return
        if kind == 'assistant':
            self.generating = False
            msg = event.get('message') or {}
            if event.get('requestedModel'):
                self._set_request_model(event['requestedModel'])
            if msg.get('model'):
                self.model = str(msg['model'])
            elif event.get('requestedModel'):
                self.model = str(event['requestedModel'])
            usage = msg.get('usage') or {}
            if usage:
                if usage.get('service_tier'):
                    self.live_params['service_tier'] = str(usage['service_tier'])
                if usage.get('speed'):
                    self.live_params['speed'] = str(usage['speed'])
                self.cache_observed |= usage.get('cache_read_input_tokens') is not None
                cached = _safe_int(usage.get('cache_read_input_tokens'))
                prompt = (_safe_int(usage.get('input_tokens')) + cached
                          + _safe_int(usage.get('cache_creation_input_tokens')))
                req_ref = event.get('requestRef')
                start_ts = self._claude_req_starts.pop(str(req_ref), None) if req_ref else None
                gen_s = (ts - start_ts) if start_ts is not None else None
                self._add_usage(msg.get('id') or event.get('uuid'),
                                prompt, _safe_int(usage.get('output_tokens')),
                                cached, None, ts, generation_override=gen_s)
            for part in msg.get('content') or []:
                if not isinstance(part, dict):
                    continue
                pt = part.get('type')
                if pt == 'text' and (part.get('text') or '').strip():
                    self._event('response', ts, text=preview(part.get('text'), 200))
                elif pt in ('thinking', 'reasoning'):
                    self._event('reasoning', ts, text=preview(part.get('thinking') or part.get('text'), 120))
                elif pt == 'tool_use':
                    self._start_tool(part.get('id'), part.get('name'),
                                     tool_detail(part.get('input')), ts)
            return
        if kind == 'user':
            msg = event.get('message') or {}
            content = msg.get('content')
            parts = content if isinstance(content, list) else []
            results = [p for p in parts if isinstance(p, dict) and p.get('type') == 'tool_result']
            if results:
                for p in results:
                    failed = p.get('is_error') is True
                    self._end_tool(p.get('tool_use_id'), ts,
                                   'error' if failed else 'success',
                                   text_chars(p.get('content')),
                                   error_text=preview(p.get('content'), 200) if failed else '')
                self._mark_generating(ts)
                return
            text = content if isinstance(content, str) else ''.join(
                p.get('text') or '' for p in parts if isinstance(p, dict) and p.get('type') == 'text')
            if text.strip():
                self.prompts += 1
                self.turns += 1
                if not self.title:
                    self.title = prompt_title(text)
                self._event('prompt', ts, text=preview(text, 200))
                self._mark_generating(ts)
            return
        if kind == 'system' and event.get('subtype') in ('error', 'api_error'):
            text = preview(event.get('error') or event.get('message'), 200)
            self.errors += 1
            self.api_errors += 1
            self.last_error_ts = ts
            self.last_error_text = text
            self._event('error', ts, text=text)

    # ------------------------------------------------------------ Antigravity
    def _close_agy_pending(self, ts, status='success', chars=0):
        while self._agy_pending_tools:
            ident = self._agy_pending_tools.popleft()
            self._end_tool(ident, ts, status, chars)

    @staticmethod
    def _agy_generic_completed_ts(content):
        if not isinstance(content, str) or 'Completed At:' not in content:
            return None
        for line in content.splitlines()[:6]:
            if line.startswith('Completed At:'):
                return to_epoch(line.split(':', 1)[1].strip())
        return None

    def _consume_antigravity(self, kind, event, ts):
        self.live_params.setdefault('provider', 'Google Antigravity')
        self.live_params.setdefault('protocol', 'Gemini Agent RPC')
        if kind == 'USER_INPUT':
            self._agy_last_gen = None
            self._close_agy_pending(ts)
            raw_content = event.get('content')
            if not self.cwd:
                ws = extract_prompt_workspace(raw_content)
                if ws:
                    self.cwd = ws
            text = preview(raw_content, 200)
            self.prompts += 1
            self.turns += 1
            if raw_content and not self.title:
                self.title = prompt_title(raw_content)
            self._event('prompt', ts, text=text)
            self._mark_generating(ts)
            return
        if kind == 'ERROR_MESSAGE':
            self.generating = False
            self._agy_last_gen = None
            text = preview(event.get('error') or event.get('content') or '模型请求失败', 200)
            self.errors += 1
            self.api_errors += 1
            self.last_error_ts = ts
            self.last_error_text = text
            self._event('error', ts, text=text)
            return
        if kind == 'GENERIC':
            raw_status = str(event.get('status') or '').upper()
            completed_ts = self._agy_generic_completed_ts(event.get('content'))
            if completed_ts is not None:
                self._agy_saw_completed_at = True
            if self._agy_last_gen is not None:
                gen_start, gen_tok, had_entry = self._agy_last_gen
                self._agy_last_gen = None
                if completed_ts is not None and gen_tok > 0:
                    gen_s = ts - gen_start
                    if 0.5 <= gen_s <= MAX_GENERATION_SECONDS:
                        row = {'at': float(ts), 'tokens': max(0, gen_tok), 'seconds': gen_s}
                        if had_entry and self.generation_history:
                            self.generation_history[-1] = row
                        else:
                            self.generation_history.append(row)
            if raw_status == 'RUNNING' and completed_ts is None:
                # Background / still-running tool snapshot: keep pending tool active.
                return
            end_ts = completed_ts or ts
            self.last_ts = max(self.last_ts or end_ts, end_ts)
            self._prev_event_ts = max(self._prev_event_ts or end_ts, end_ts)
            failed = (raw_status == 'ERROR' or bool(event.get('error')))
            status = 'error' if failed else 'success'
            chars = text_chars(event.get('content'))
            if self._agy_pending_tools:
                ident = self._agy_pending_tools.popleft()
                self._end_tool(ident, end_ts, status, chars)
            elif failed:
                self.errors += 1
                self.tool_failures += 1
            if failed:
                text = preview(event.get('error') or event.get('content'), 200)
                self.last_error_ts = end_ts
                self.last_error_text = text
                self._event('error', end_ts, text=text)
            if not self._agy_pending_tools:
                self._mark_generating(end_ts)
            return
        if kind == 'PLANNER_RESPONSE':
            self.generating = False
            self._agy_last_gen = None
            self._close_agy_pending(ts)
            model = event.get('model')
            if model:
                self.model = str(model)
                low = self.model.lower()
                for eff in ('xhigh', 'high', 'medium', 'low'):
                    if low.endswith('-' + eff) or f'({eff})' in low:
                        self.effort = eff
                        break
            is_err = str(event.get('status') or '').upper() == 'ERROR' or bool(event.get('error'))
            if is_err:
                text = preview(event.get('error') or '模型请求失败', 200)
                self.errors += 1
                self.api_errors += 1
                self.last_error_ts = ts
                self.last_error_text = text
                self._event('error', ts, text=text)
            if event.get('thinking'):
                self.live_params['thinking_mode'] = 'adaptive'
                self._event('reasoning', ts, text=preview(event.get('thinking'), 120))
            in_tok = _safe_int(event.get('input_tokens'))
            out_tok = _safe_int(event.get('output_tokens'))
            self.cache_observed |= event.get('cache_read_tokens') is not None
            cache_tok = _safe_int(event.get('cache_read_tokens'))
            total_prompt = in_tok + cache_tok
            if total_prompt or out_tok:
                # In real Antigravity logs, PLANNER_RESPONSE.created_at is the step
                # start time; defer speed calculation to the following GENERIC start
                # once Completed At timestamps are observed.
                before_len = len(self.generation_history)
                gen_override = False if self._agy_saw_completed_at else None
                self._add_usage(f"agy:{event.get('step_index') or self._seq}",
                                total_prompt, out_tok, cache_tok, None, ts,
                                generation_override=gen_override)
                if out_tok > 0 and not is_err and (event.get('tool_calls') or []):
                    had_entry = len(self.generation_history) > before_len
                    self._agy_last_gen = (ts, out_tok, had_entry)
            for tc in event.get('tool_calls') or []:
                if isinstance(tc, dict):
                    name = tc.get('name') or tc.get('tool') or 'tool'
                    ident = tc.get('id') or f"agy-tc-{event.get('step_index')}-{name}-{self._seq}"
                    tc_args = tc.get('args') or tc.get('arguments')
                    if not self.cwd:
                        ws = _extract_tool_workspace(tc_args)
                        if ws:
                            self.cwd = ws
                    self._start_tool(ident, name, tool_detail(tc_args), ts)
                    self._agy_pending_tools.append(ident)
            if event.get('content'):
                self._event('response', ts, text=preview(event.get('content'), 200))

    # ------------------------------------------------------------------ ZCode
    def _consume_zcode(self, kind, event, ts):
        model_info = event.get('model')
        if isinstance(model_info, dict):
            if model_info.get('modelId'):
                self.model = str(model_info['modelId'])
            if model_info.get('providerId'):
                self.live_params['provider'] = str(model_info['providerId'])
        elif isinstance(model_info, str) and model_info:
            self.model = model_info
        self.live_params.setdefault('protocol', 'ZCode Agent API')
        req = event.get('request') if isinstance(event.get('request'), dict) else {}
        body = req.get('body') if isinstance(req.get('body'), dict) else {}
        if body:
            if body.get('model'):
                self._set_request_model(body['model'])
            if body.get('max_tokens') or body.get('max_completion_tokens'):
                self.live_params['max_output_tokens'] = _safe_int(
                    body.get('max_completion_tokens') or body.get('max_tokens'))
            if body.get('temperature') is not None:
                self.live_params['temperature'] = body['temperature']
            if body.get('top_p') is not None:
                self.live_params['top_p'] = body['top_p']
            if body.get('reasoning_effort'):
                self.effort = str(body['reasoning_effort'])
            if isinstance(body.get('thinking'), dict) and body['thinking'].get('type'):
                self.live_params['thinking_mode'] = str(body['thinking']['type'])
        resp = event.get('response') if isinstance(event.get('response'), dict) else {}
        usage = resp.get('usage') if isinstance(resp.get('usage'), dict) else {}
        if usage:
            self.turns += 1
            out_tok = _safe_int(usage.get('outputTokens') or usage.get('completion_tokens'))
            in_tok = _safe_int(usage.get('inputTokens') or usage.get('prompt_tokens'))
            self.cache_observed |= usage.get('cacheReadTokens') is not None
            cached = _safe_int(usage.get('cacheReadTokens'))
            dur_ms = event.get('durationMs')
            gen_s = (float(dur_ms) / 1000.0) if isinstance(dur_ms, (int, float)) and dur_ms > 50 else None
            self._add_usage(event.get('requestId') or resp.get('responseId') or self._seq,
                            in_tok, out_tok, cached, None, ts, generation_override=gen_s)
        for tc in resp.get('toolCalls') or []:
            if isinstance(tc, dict):
                ident = tc.get('toolCallId') or tc.get('id') or f'zc-{self._seq}'
                self._start_tool(ident, tc.get('toolName') or tc.get('name') or 'tool',
                                 tool_detail(tc.get('args') or tc.get('input')), ts)
                self._end_tool(ident, ts, 'success', 0)

    # ---------------------------------------------------------- DeepSeek Harness
    def _consume_dsh(self, kind, event, ts):
        data = event.get('data') if isinstance(event.get('data'), dict) else {}
        self.live_params.setdefault('protocol', 'DeepSeek Harness')
        if kind == 'session':
            if event.get('id'):
                self.session_id = str(event['id']).lower()
            if event.get('cwd'):
                self.cwd = str(event['cwd'])
            return
        if kind == 'session/title':
            title = preview(data.get('title'), 100)
            if title:
                self.title = title
            return
        if kind == 'sandbox/mode' and data.get('mode'):
            self.live_params['sandbox'] = str(data['mode'])
            return
        if kind == 'approval/policy' and data.get('policy'):
            self.live_params['approval'] = str(data['policy'])
            return
        if kind == 'request/header':
            header = data.get('header') if isinstance(data.get('header'), dict) else {}
            cfg = header.get('config') if isinstance(header.get('config'), dict) else {}
            if cfg.get('model'):
                self.model = str(cfg['model'])
                self._set_request_model(cfg['model'])
            if cfg.get('provider'):
                self.live_params['provider'] = str(cfg['provider'])
            if cfg.get('maxTokens') or cfg.get('maxOutputTokens'):
                self.live_params['max_output_tokens'] = _safe_int(
                    cfg.get('maxTokens') or cfg.get('maxOutputTokens'))
            if cfg.get('contextWindow'):
                self.context_window = _safe_int(cfg['contextWindow'])
            if cfg.get('reasoningEffort'):
                self.effort = str(cfg['reasoningEffort'])
            if cfg.get('temperature') is not None:
                self.live_params['temperature'] = cfg['temperature']
            if cfg.get('topP') is not None:
                self.live_params['top_p'] = cfg['topP']
            return
        if kind == 'user/message':
            self.prompts += 1
            self.turns += 1
            self._mark_generating(ts)
            return
        if kind == 'assistant/message':
            self.generating = False
            usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
            if usage:
                self.cache_observed |= usage.get('cacheReadTokens') is not None
                self._add_usage(
                    f"dsh:{event.get('seq') or self._seq}",
                    _safe_int(usage.get('inputTokens')),
                    _safe_int(usage.get('outputTokens')),
                    _safe_int(usage.get('cacheReadTokens')),
                    None, ts)
            return
        if kind == 'tool/call':
            self._start_tool(data.get('callId'), data.get('name') or 'tool',
                             tool_detail(data.get('arguments')), ts)
            return
        if kind == 'tool/result':
            msg = data.get('message') if isinstance(data.get('message'), dict) else {}
            src = msg.get('source') if isinstance(msg.get('source'), dict) else {}
            failed = bool(msg.get('isError'))
            self._end_tool(src.get('callId') or data.get('callId'), ts,
                           'error' if failed else 'success',
                           text_chars(msg.get('content')),
                           error_text=preview(msg.get('content'), 200) if failed else '')
            self._mark_generating(ts)

    # ------------------------------------------------------------- primitives
    def _set_request_model(self, model):
        raw = str(model or '').strip()
        if raw and raw.lower() not in ('default', 'auto', '—'):
            self.request_model = raw

    def _event(self, kind, ts, **fields):
        self._seq += 1
        row = {'seq': self._seq, 'ts': ts, 'kind': kind}
        row.update(fields)
        self.events.append(row)
        self.last_kind = kind

    def _start_tool(self, ident, name, detail, ts, fingerprint=None):
        ident = str(ident or f'{self.adapter.key}:auto:{self._seq}')
        if ident in self._pending:
            return
        name = str(name or 'tool')
        call = {
            'id': ident, 'name': name, 'detail': detail or '',
            'fingerprint': fingerprint or detail or '',
            'category': classify_tool(name), 'start': ts, 'end': None,
            'status': 'running', 'chars': 0,
        }
        self._pending[ident] = call
        self.tools.append(call)
        self.tool_counts[name] += 1
        self.category_counts[call['category']] += 1
        self.last_tool = name
        self._event('tool_start', ts, tool=name, detail=call['detail'],
                    call_id=ident, status='running')

    def _end_tool(self, ident, ts, status, chars=0, error_text=''):
        if not ident:
            return
        ident = str(ident)
        call = self._pending.pop(ident, None)
        if call is None:
            call = {'id': ident, 'name': 'tool', 'detail': '',
                    'category': 'other', 'start': ts, 'end': None,
                    'status': 'running', 'chars': 0}
            self.tools.append(call)
        call['end'] = ts
        call['status'] = status
        call['chars'] = _safe_int(chars)
        err_msg = str(error_text or '').strip() if status == 'error' else ''
        if err_msg:
            call['error'] = err_msg
        if status == 'error':
            # A failed tool call is normal agent behaviour; it counts as an
            # error but does not turn the whole session into an error state.
            self.errors += 1
            self.tool_failures += 1
            self.last_error_text = f"{call['name']}: {err_msg or call.get('detail', '')}".strip()
        else:
            self.tool_successes += 1
        duration = max(0.0, ts - call['start']) if call.get('start') else None
        ev_fields = {'tool': call['name'], 'detail': call.get('detail', ''),
                     'call_id': ident, 'status': status, 'duration': duration}
        if err_msg:
            ev_fields['text'] = err_msg
        self._event('tool_end', ts, **ev_fields)

    def _add_usage(self, ident, input_tokens, output_tokens, cached, credit, ts,
                   ratio=None, generation_override=None,
                   last_input_override=None, last_cached_override=None):
        key = str(ident or f'usage:{self._seq}')
        if key in self._usage_keys:
            return
        self._usage_keys.add(key)
        if not (input_tokens or output_tokens or credit):
            return
        self.input_tokens += max(0, input_tokens)
        self.output_tokens += max(0, output_tokens)
        self.cached_tokens += max(0, cached)
        if input_tokens:
            self.last_input_tokens = max(0, input_tokens)
        eff_in = last_input_override if (last_input_override is not None and last_input_override > 0) else input_tokens
        eff_cached = last_cached_override if last_cached_override is not None else cached
        if self.cache_observed and eff_in > 0:
            self.last_usage_input_tokens = max(0, int(eff_in))
            self.last_cached_tokens = max(0, min(int(eff_cached), self.last_usage_input_tokens))
        if credit:
            self.credits += float(credit)
            self.credits_seen = True
        if ratio is not None:
            try:
                self.context_ratio = float(ratio)
            except (TypeError, ValueError):
                pass
        if output_tokens:
            self.usage_history.append((ts, output_tokens))
            if generation_override is False:
                generation = None
            elif (generation_override is not None
                  and 0.05 <= float(generation_override) <= MAX_GENERATION_SECONDS):
                generation = float(generation_override)
            else:
                generation = self._generation_seconds(ts)
            if generation is not None:
                self.generation_history.append({
                    'at': float(ts), 'tokens': max(0, output_tokens),
                    'seconds': generation})

    # -------------------------------------------------------------- snapshot
    def snapshot(self, now, running, process_running=True):
        pending = list(self._pending.values())
        age = (now - self.last_ts) if self.last_ts else None
        finished = [call for call in self.tools if call.get('end')]
        busy = _union_seconds((call.get('start'), call.get('end'))
                              for call in finished)
        durations = [max(0.0, call['end'] - call['start']) for call in finished
                     if call.get('start') and call.get('end')]
        seen = Counter()
        failed_keys = set()
        output_sigs = {}
        for call in list(self.tools)[-40:]:
            name = call.get('name') or ''
            fp = call.get('fingerprint') or call.get('detail') or ''
            if not fp or name == 'write_stdin':
                continue
            key = (name, fp)
            seen[key] += 1
            if call.get('status') == 'error':
                failed_keys.add(key)
            if call.get('end') is not None:
                output_sigs.setdefault(key, set()).add((call.get('status'), call.get('chars')))
        repeats = sum(
            count - 1 for key, count in seen.items()
            if (count >= 2 and key in failed_keys)
            or (count >= 3 and len(output_sigs.get(key) or ()) <= 1)
        )
        is_generating = bool(
            self.generating
            and (self.generating_from is None
                 or 0.0 <= (now - self.generating_from) <= MAX_GENERATION_SECONDS)
        )
        if not process_running:
            status = 'offline'
        elif not running:
            status = 'ended'
        elif pending:
            status = 'tool'
        elif self.last_error_ts and now - self.last_error_ts < 30:
            status = 'error'
        elif is_generating:
            status = 'thinking'
        elif age is not None and age <= 8:
            status = 'thinking'
        elif age is not None and age <= 120:
            status = 'waiting'
        else:
            status = 'idle'
        recent = [dict(call) for call in list(self.tools)[-12:]]
        for call in recent:
            call['duration'] = (max(0.0, call['end'] - call['start'])
                                if call.get('end') and call.get('start') else None)
        if self.model and (self.context_window is None
                           or (not self._explicit_context_window and self.model != self._last_model_for_window)):
            self._last_model_for_window = self.model
            inferred = infer_context_window(self.adapter, self.model)
            if inferred:
                self.context_window = inferred
        ratio = self.context_ratio
        if ratio is None and self.context_window and self.last_input_tokens:
            ratio = self.last_input_tokens / float(self.context_window)
        rate = 0.0
        if self.usage_history:
            cutoff = now - 60.0
            rate = sum(tokens for ts, tokens in self.usage_history if ts >= cutoff)
        # Model output speed: only completed requests, only their own
        # generation window.  Prefer requests within MODEL_SPEED_WINDOW, and
        # retain the latest measured requests when a live session pauses so the
        # gauge continues to reflect real model generation speed rather than
        # falling back to session throughput.
        recent_rows = [row for row in self.generation_history
                       if row['at'] >= now - MODEL_SPEED_WINDOW]
        speed_pool = recent_rows if recent_rows else list(self.generation_history)
        model_rows = speed_pool[-3:]
        model_tps = model_last = model_peak = None
        if model_rows:
            seconds = sum(row['seconds'] for row in model_rows)
            tokens = sum(row['tokens'] for row in model_rows)
            if seconds > 0:
                model_tps = round(tokens / seconds, 2)
            last = model_rows[-1]
            if last['seconds'] > 0:
                model_last = round(last['tokens'] / last['seconds'], 2)
        for row in speed_pool:
            if row['seconds'] > 0:
                value = row['tokens'] / row['seconds']
                model_peak = value if model_peak is None else max(model_peak, value)
        last_cache_rate = (
            round(min(1.0, max(0.0, self.last_cached_tokens / self.last_usage_input_tokens)), 4)
            if (self.cache_observed and self.last_cached_tokens is not None and self.last_usage_input_tokens > 0)
            else None
        )
        avg_cache_rate = (
            round(min(1.0, max(0.0, self.cached_tokens / self.input_tokens)), 4)
            if (self.cache_observed and self.input_tokens > 0 and 0 <= self.cached_tokens <= self.input_tokens)
            else None
        )
        return {
            'id': f"{self.adapter.key}:{self.session_id}",
            'agent': self.adapter.key,
            'agent_label': self.adapter.label,
            'edition': self.adapter.edition,
            'accent': self.adapter.accent,
            'session_id': self.session_id,
            'path': str(self.path),
            'project': self.project,
            'cwd': self.cwd,
            'title': self.title or self.project or '未命名会话',
            'model': self.model or '—',
            'request_model': self.request_model,
            'effort': self.effort,
            'context_window': self.context_window,
            'live_params': dict(self.live_params),
            'running': bool(running),
            'status': status,
            'status_text': STATUS_TEXT.get(status, status),
            'age_seconds': age,
            'generating': is_generating,
            'generating_seconds': (max(0.0, now - self.generating_from)
                                   if is_generating and self.generating_from
                                   else None),
            'started_at': self.first_ts,
            'last_event_at': self.last_ts,
            'turns': self.turns,
            'prompts': self.prompts,
            'tool_calls': sum(self.tool_counts.values()),
            'tool_errors': self.errors,
            'tool_successes': self.tool_successes,
            'tool_failures': self.tool_failures,
            'api_errors': self.api_errors,
            'tool_busy_seconds': round(busy, 3),
            'tool_avg_seconds': (round(sum(durations) / len(durations), 4)
                                 if durations else None),
            'repeat_calls': repeats,
            'last_error': self.last_error_text,
            'last_tool': self.last_tool,
            'tools': dict(self.tool_counts.most_common(8)),
            'categories': dict(self.category_counts),
            'input_tokens': self.input_tokens,
            'output_tokens': self.output_tokens,
            'cached_tokens': self.cached_tokens if self.cache_observed or self.cached_tokens else None,
            'last_input_tokens': self.last_input_tokens,
            'last_cached_tokens': self.last_cached_tokens if self.cache_observed else None,
            'last_cache_input_tokens': self.last_usage_input_tokens if (self.cache_observed and self.last_usage_input_tokens > 0) else None,
            'last_cache_rate': last_cache_rate,
            'avg_cache_rate': avg_cache_rate,
            'context_ratio': ratio,
            'output_rate': rate,
            'output_tps': round(rate / 60.0, 2),
            'model_tps': model_tps,
            'model_last_tps': model_last,
            'model_peak_tps': round(model_peak, 2) if model_peak is not None else None,
            'model_requests': len(recent_rows),
            'model_window_seconds': MODEL_SPEED_WINDOW,
            'usage_series': [[round(ts, 3), tokens]
                             for ts, tokens in list(self.usage_history)[-60:]],
            'speed_series': [[round(row['at'], 3), round(row['tokens'] / row['seconds'], 2)]
                             for row in list(self.generation_history)[-60:]
                             if row.get('seconds') and row['seconds'] > 0],
            'activity_seconds': ((self.last_ts - self.first_ts)
                                 if self.first_ts and self.last_ts else None),
            'credits': round(self.credits, 6) if self.credits_seen else None,
            'pending': [{
                'name': call['name'],
                'detail': call.get('detail', ''),
                'start': call.get('start'),
                'started': (round(max(0.0, call['start'] - self.first_ts), 2)
                            if call.get('start') and self.first_ts else 0.0),
                'category': call.get('category') or 'other',
                'category_label': CATEGORY_LABELS.get(call.get('category'), '其他工具'),
                'elapsed_seconds': (round(max(0.0, now - call['start']), 2)
                                    if call.get('start') else None),
            } for call in pending],
            'recent_tools': recent,
            'events': [dict(event) for event in list(self.events)[-80:]],
            'malformed_lines': self.malformed,
            'journal_bytes': self.size,
            'journal_mtime': self.mtime,
            'journal': True,
        }


# ------------------------------------------------------------------- service
class LiveAgentService:
    """Background discovery + tailing; ``snapshot()`` is cheap and read-only."""

    def __init__(self, adapters=ADAPTERS, interval=1.2, discovery_interval=6.0,
                 session_window=DEFAULT_SESSION_WINDOW,
                 sessions_per_adapter=DEFAULT_SESSIONS_PER_ADAPTER,
                 on_refresh=None):
        self.adapters = tuple(adapters)
        self.interval = interval
        self.discovery_interval = discovery_interval
        self.session_window = session_window
        self.sessions_per_adapter = sessions_per_adapter
        self._on_refresh = on_refresh
        self._lock = threading.RLock()
        self._states = {}
        self._processes = {}
        self._thread = None
        self._stop = threading.Event()
        self._last_discovery = 0.0
        self._last_scan = 0.0
        self._scan_seconds = 0.0
        self._started_at = None
        self._error = ''
        self._scanned = {}
        self._sqlite_sessions = {}
        self._cached_snapshot = None
        self._published_snapshot = None
        self._scan_seq = 0
        self._cached_scan_seq = -1
        self._cached_at = 0.0
        self._paused = False
        self._scanning = False

    def sync_adapters(self, adapters):
        """Atomically update active adapters when newly discovered agents appear."""
        new_tuple = tuple(adapters)
        with self._lock:
            if tuple(a.key for a in self.adapters) == tuple(a.key for a in new_tuple):
                return False
            self.adapters = new_tuple
            self._last_discovery = 0.0
            return True

    def set_paused(self, paused):
        """Throttle background scanning while no monitoring page is active."""
        self._paused = bool(paused)

    # --------------------------------------------------------------- lifecycle
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='live-agents',
                                        daemon=True)
        self._thread.start()

    def stop(self, timeout=3.0):
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout)

    def _run(self):
        while not self._stop.is_set():
            if not self._paused:
                try:
                    self.refresh_once()
                except Exception as exc:  # never take the UI down
                    with self._lock:
                        self._error = f'{type(exc).__name__}: {exc}'
            wait_s = self.interval * 4.0 if self._paused else self.interval
            if self._stop.wait(wait_s):
                break

    # ---------------------------------------------------------------- refresh
    def refresh_once(self):
        start = time.perf_counter()
        now = time.time()
        self._scanning = True
        seq = None
        try:
            with self._lock:
                if now - self._last_discovery >= self.discovery_interval or not self._processes:
                    self._processes = discover_processes(self.adapters)
                    self._last_discovery = now
                processes = self._processes
                scanned = {}
                sqlite_sessions = {}
                for adapter in self.adapters:
                    proc = processes.get(adapter.key) or {}
                    active_ids = proc.get('session_ids') or set()
                    if adapter.sqlite_db:
                        scanned[adapter.key] = []
                        sqlite_sessions[adapter.key] = self._scan_opencode_db(
                            adapter, now, bool(proc.get('running')), proc)
                        continue
                    recent_ids = {
                        st.session_id for (ak, _), st in self._states.items()
                        if ak == adapter.key and st.last_ts and (now - st.last_ts) <= self.session_window
                    }
                    rows = scan_sessions(adapter.data_root, self.session_window,
                                         self.sessions_per_adapter, active_ids,
                                         adapter.sessions_subdir, adapter.session_id_sep,
                                         adapter.session_glob, recent_ids=recent_ids)
                    scanned[adapter.key] = rows
                    for row in rows:
                        key = (adapter.key, str(row['path']))
                        state = self._states.get(key)
                        if state is None:
                            state = SessionState(adapter, row['path'], row['project'],
                                                 row['session_id'])
                            self._states[key] = state
                        state.read_new()
                self._scanned = scanned
                self._sqlite_sessions = sqlite_sessions
                self._prune(now)
                self._last_scan = now
                self._scan_seq += 1
                self._scan_seconds = time.perf_counter() - start
                if self._started_at is None:
                    self._started_at = now
                # Pre-build and atomically publish the immutable snapshot on the
                # background thread so UI ``snapshot()`` never blocks on locks or
                # serialises full-session construction on the Tk main thread.
                published = self._build_snapshot(now)
                self._cached_snapshot = published
                self._published_snapshot = published
                self._cached_scan_seq = self._scan_seq
                self._cached_at = now
                seq = self._scan_seq
        finally:
            self._scanning = False
        if seq is not None and callable(self._on_refresh):
            try:
                self._on_refresh(seq)
            except Exception:
                pass

    def _prune(self, now):
        keep = {(adapter.key, str(row['path'])) for adapter, rows in
                ((adapter, self._scanned.get(adapter.key, [])) for adapter in self.adapters)
                for row in rows}
        for key, state in list(self._states.items()):
            if key in keep:
                continue
            last = state.last_ts or state.mtime or 0
            if now - last > self.session_window:
                self._states.pop(key, None)

    def _scan_opencode_db(self, adapter, now, process_running, proc):
        """Read-only snapshot of recent OpenCode sessions from opencode.db."""
        import contextlib
        import sqlite3
        db = adapter.data_root / adapter.sqlite_db
        if not db.is_file():
            return []
        cutoff_ms = (now - self.session_window) * 1000.0
        items = []
        try:
            with contextlib.closing(sqlite3.connect(
                    f'file:{db.as_posix()}?mode=ro', uri=True, timeout=2.0)) as con:
                rows = con.execute(
                    'SELECT id, directory, title, model, agent, tokens_input, '
                    'tokens_output, tokens_cache_read, cost, time_created, '
                    'time_updated, time_busy, time_idle, idle_outcome '
                    'FROM session_v2 ORDER BY time_updated DESC LIMIT ?',
                    (int(self.sessions_per_adapter or 6),)).fetchall()
                msg_by_session = {}
                for (sid, *_rest) in rows:
                    try:
                        msgs = con.execute(
                            "SELECT time_created, time_updated, data FROM session_message "
                            "WHERE session_id=? AND type='assistant' ORDER BY seq DESC LIMIT 8",
                            (sid,)).fetchall()
                        msg_by_session[sid] = msgs
                    except Exception:
                        msg_by_session[sid] = []
        except Exception:
            return []
        for row in rows:
            (sid, directory, title, model_raw, agent_mode, t_in, t_out, t_cache,
             cost, t_created, t_updated, t_busy, t_idle, outcome) = row
            updated_s = to_epoch(t_updated)
            created_s = to_epoch(t_created)
            if not process_running and updated_s and (now - updated_s) > self.session_window:
                continue
            model_obj = {}
            if isinstance(model_raw, str) and model_raw.strip().startswith('{'):
                try:
                    model_obj = json.loads(model_raw)
                except ValueError:
                    model_obj = {}
            model_id = str(model_obj.get('id') or (model_raw if isinstance(model_raw, str) else '') or '—')
            provider = str(model_obj.get('providerID') or '')
            effort = str(model_obj.get('variant') or '')
            # Extract real per-request output speed & latest prompt context from assistant messages
            gen_samples = []
            latest_ctx_input = 0
            latest_cache_read = None
            latest_cache_input = None
            for m_created, m_updated, m_raw in reversed(msg_by_session.get(sid) or []):
                try:
                    m_data = json.loads(m_raw) if isinstance(m_raw, str) else {}
                except ValueError:
                    continue
                t_info = m_data.get('time') if isinstance(m_data.get('time'), dict) else {}
                t0 = to_epoch(t_info.get('created') or m_created)
                t1 = to_epoch(t_info.get('completed') or t_info.get('streamed') or m_updated)
                toks = m_data.get('tokens') if isinstance(m_data.get('tokens'), dict) else {}
                out_m = _safe_int(toks.get('output'))
                in_m = _safe_int(toks.get('input'))
                cache_obj = toks.get('cache') if isinstance(toks.get('cache'), dict) else {}
                cache_read_m = _safe_int(cache_obj.get('read'))
                cache_m = cache_read_m + _safe_int(cache_obj.get('write'))
                prompt_m = in_m + cache_m
                if prompt_m:
                    latest_ctx_input = prompt_m
                    if cache_obj.get('read') is not None:
                        latest_cache_input = prompt_m
                        latest_cache_read = max(0, min(cache_read_m, prompt_m))
                if t0 and t1 and out_m > 0:
                    span = float(t1) - float(t0)
                    if 0.05 <= span <= MAX_GENERATION_SECONDS:
                        gen_samples.append((float(t1), out_m, span))
            model_tps = model_last = model_peak = None
            speed_series = []
            if gen_samples:
                last_three = gen_samples[-3:]
                tot_s = sum(s for _at, _tok, s in last_three)
                tot_tok = sum(tok for _at, tok, _s in last_three)
                if tot_s > 0:
                    model_tps = round(tot_tok / tot_s, 2)
                model_last = round(last_three[-1][1] / last_three[-1][2], 2)
                for at, tok, sp in gen_samples:
                    rate_val = tok / sp
                    model_peak = rate_val if model_peak is None else max(model_peak, rate_val)
                    speed_series.append([round(at, 3), round(rate_val, 2)])
            ctx_win = infer_context_window(adapter, model_id)
            last_in = latest_ctx_input or _safe_int(t_in)
            ctx_ratio = (last_in / float(ctx_win)) if (ctx_win and last_in) else None
            busy_s = to_epoch(t_busy)
            idle_s = to_epoch(t_idle)
            is_busy = bool(busy_s and (not idle_s or busy_s > idle_s))
            session_running = bool(process_running and (is_busy or (updated_s and now - updated_s <= ACTIVE_SESSION_GRACE_SECONDS)))
            age = (now - updated_s) if updated_s else None
            status = ('offline' if not process_running else
                      'thinking' if is_busy else
                      'waiting' if (session_running and age is not None and age <= 120) else
                      'ended' if not session_running else 'idle')
            live_params = {'protocol': 'OpenCode Agent SDK'}
            if provider:
                live_params['provider'] = 'OpenCode Go' if provider == 'opencode-go' else provider
            if agent_mode:
                live_params['agent_mode'] = str(agent_mode)
            oc_in = _safe_int(t_in)
            oc_cache = _safe_int(t_cache) if t_cache is not None else None
            oc_last_rate = (
                round(min(1.0, max(0.0, latest_cache_read / latest_cache_input)), 4)
                if (latest_cache_read is not None and latest_cache_input)
                else None
            )
            oc_avg_rate = (
                round(min(1.0, max(0.0, oc_cache / oc_in)), 4)
                if (oc_cache is not None and oc_in > 0 and 0 <= oc_cache <= oc_in)
                else None
            )
            items.append({
                'id': f'{adapter.key}:{str(sid).lower()}',
                'agent': adapter.key,
                'agent_label': adapter.label,
                'edition': adapter.edition,
                'accent': adapter.accent,
                'session_id': str(sid).lower(),
                'path': str(db),
                'project': Path(directory).name if directory else '',
                'cwd': str(directory or ''),
                'title': str(title or 'OpenCode 会话'),
                'model': model_id,
                'request_model': '',
                'effort': effort,
                'context_window': ctx_win,
                'live_params': live_params,
                'running': session_running,
                'status': status,
                'status_text': STATUS_TEXT.get(status, status),
                'age_seconds': age,
                'generating': is_busy and process_running,
                'generating_seconds': (max(0.0, now - busy_s) if is_busy and busy_s else None),
                'started_at': created_s,
                'last_event_at': updated_s,
                'turns': 1 if (t_out or 0) > 0 else 0,
                'prompts': 1 if (t_in or 0) > 0 else 0,
                'tool_calls': 0, 'tool_errors': 0, 'tool_successes': 0,
                'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 0.0,
                'tool_avg_seconds': None, 'repeat_calls': 0, 'last_error': '',
                'last_tool': '', 'tools': {}, 'categories': {},
                'input_tokens': oc_in, 'output_tokens': _safe_int(t_out),
                'cached_tokens': oc_cache, 'last_input_tokens': last_in,
                'last_cached_tokens': latest_cache_read,
                'last_cache_input_tokens': latest_cache_input,
                'last_cache_rate': oc_last_rate,
                'avg_cache_rate': oc_avg_rate,
                'context_ratio': ctx_ratio, 'output_rate': 0.0, 'output_tps': 0.0,
                'model_tps': model_tps, 'model_last_tps': model_last,
                'model_peak_tps': round(model_peak, 2) if model_peak is not None else None,
                'model_requests': len(gen_samples), 'model_window_seconds': MODEL_SPEED_WINDOW,
                'usage_series': [], 'speed_series': speed_series[-60:],
                'activity_seconds': ((updated_s - created_s) if updated_s and created_s else None),
                'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
                'malformed_lines': 0, 'journal_bytes': 0, 'journal_mtime': updated_s or 0.0,
                'pid': proc.get('main_pid'), 'exe': proc.get('exe'),
                'active': session_running, 'journal': True,
            })
        return items

    def _synthetic_agent(self, adapter, proc, session_id, now):
        """A live session known only from the process command line."""
        return {
            'id': f'{adapter.key}:{session_id}',
            'agent': adapter.key,
            'agent_label': adapter.label,
            'edition': adapter.edition,
            'accent': adapter.accent,
            'session_id': session_id,
            'path': '',
            'project': '',
            'cwd': '',
            'title': '活跃会话 · 日志尚未落盘',
            'model': '—',
            'request_model': '',
            'effort': '',
            'context_window': None,
            'live_params': {},
            'running': True,
            'status': 'waiting',
            'status_text': '等待输入',
            'age_seconds': None,
            'started_at': None,
            'last_event_at': None,
            'turns': 0,
            'prompts': 0,
            'tool_calls': 0,
            'tool_errors': 0,
            'tool_successes': 0,
            'tool_failures': 0,
            'api_errors': 0,
            'tool_busy_seconds': 0.0,
            'tool_avg_seconds': None,
            'repeat_calls': 0,
            'last_error': '',
            'tools': {},
            'categories': {},
            'input_tokens': 0,
            'output_tokens': 0,
            'cached_tokens': None,
            'last_input_tokens': 0,
            'last_cached_tokens': None,
            'last_cache_input_tokens': None,
            'last_cache_rate': None,
            'avg_cache_rate': None,
            'context_ratio': None,
            'output_rate': 0.0,
            'output_tps': 0.0,
            'model_tps': None,
            'model_last_tps': None,
            'model_peak_tps': None,
            'model_requests': 0,
            'model_window_seconds': MODEL_SPEED_WINDOW,
            'generating': False,
            'generating_seconds': None,
            'usage_series': [],
            'speed_series': [],
            'activity_seconds': None,
            'credits': None,
            'pending': [],
            'recent_tools': [],
            'events': [],
            'malformed_lines': 0,
            'journal_bytes': 0,
            'journal_mtime': 0.0,
            'pid': proc.get('main_pid'),
            'exe': proc.get('exe'),
            'active': True,
            'journal': False,
        }

    # --------------------------------------------------------------- snapshot
    def snapshot(self):
        published = self._published_snapshot
        if (published is not None
                and self._scan_seq > 0
                and self._cached_scan_seq == self._scan_seq
                and self._cached_snapshot is published):
            return published
        now = time.time()
        # The first pass may read a large journal; never freeze the Tk thread
        # behind it.  A slightly stale snapshot is preferable to a stalled UI.
        if not self._lock.acquire(timeout=0.04):
            cached = self._published_snapshot or self._cached_snapshot
            return cached if cached is not None else self._empty_snapshot(now)
        try:
            if (self._cached_snapshot is not None
                    and self._scan_seq > 0
                    and self._cached_scan_seq == self._scan_seq
                    and (now - self._cached_at) < 0.8):
                return self._cached_snapshot
            result = self._build_snapshot(now)
            self._cached_snapshot = result
            self._published_snapshot = result
            self._cached_scan_seq = self._scan_seq
            self._cached_at = now
            return result
        finally:
            self._lock.release()

    def _empty_snapshot(self, now):
        sources = [{
            'key': adapter.key, 'label': adapter.label,
            'edition': adapter.edition, 'accent': adapter.accent,
            'kind': adapter.kind,
            'runtime_channel': '', 'desktop_running': False, 'cli_running': False,
            'root': str(adapter.data_root), 'running': False, 'pids': [],
            'main_pid': None, 'exe': None, 'session_count': 0,
            'running_sessions': 0, 'last_event_at': None,
            'active_session': None, 'model': '—', 'effort': '',
            'context_window': None, 'live_params': {}, 'status': 'offline',
        } for adapter in self.adapters]
        return {
            'generated_at': now, 'scan_seconds': self._scan_seconds,
            'sources': sources, 'agents': [], 'events': [],
            'totals': {'sources': len(sources), 'running': 0, 'agents': 0,
                       'live_agents': 0, 'tool_calls': 0, 'output_tokens': 0},
            'error': self._error,
        }

    def _build_snapshot(self, now):
        processes = self._processes or {}
        agents = []
        sources = []
        for adapter in self.adapters:
            proc = processes.get(adapter.key) or {}
            running = bool(proc.get('running'))
            active_ids = proc.get('session_ids') or set()
            dyn_label, dyn_kind, runtime_channel = adapter.label, adapter.kind, ''
            if running:
                exes = proc.get('exes') or ([proc['exe']] if proc.get('exe') else [])
                runtime_channel, dyn_label, dyn_kind = _classify_runtime_channel(adapter, exes)
            desktop_running = bool(running and (runtime_channel in ('desktop', 'both') or (not runtime_channel and 'desktop' in str(dyn_kind or '').lower())))
            cli_running = bool(running and (runtime_channel in ('cli', 'both') or (not runtime_channel and 'cli' in str(dyn_kind or '').lower())))
            rows = self._scanned.get(adapter.key, [])
            source_agents = []
            if adapter.sqlite_db:
                for item in self._sqlite_sessions.get(adapter.key, []):
                    agents.append(item)
                    source_agents.append(item)
            for row in rows:
                state = self._states.get((adapter.key, str(row['path'])))
                if state is None:
                    continue
                if adapter.key == 'antigravity' and state.ingested_lines > 0 and state.prompts == 0:
                    # Subagent transcripts start with SYSTEM_MESSAGE and have no USER_INPUT
                    continue
                last_activity = max(state.mtime or 0.0, state.last_ts or 0.0)
                session_running = running and (
                    state.session_id in active_ids
                    or bool(state._pending)
                    or (now - last_activity) <= ACTIVE_SESSION_GRACE_SECONDS)
                item = state.snapshot(now, session_running, running)
                item['agent_label'] = dyn_label
                if runtime_channel:
                    item['runtime_channel'] = runtime_channel
                item['pid'] = proc.get('main_pid')
                item['exe'] = proc.get('exe')
                item['active'] = bool(row.get('active'))
                agents.append(item)
                source_agents.append(item)
            # A desktop app can hold a session that has not flushed a journal
            # yet (WorkBuddy keeps the session id on its sidecar command line).
            # Surface it so a running instance never looks offline.
            known = {item['session_id'] for item in source_agents}
            for sid in sorted(active_ids - known):
                item = self._synthetic_agent(adapter, proc, sid, now)
                item['agent_label'] = dyn_label
                if runtime_channel:
                    item['runtime_channel'] = runtime_channel
                agents.append(item)
                source_agents.append(item)
            source_agents.sort(
                key=lambda item: (1 if item.get('journal') else 0,
                                  item['running'], item['last_event_at'] or 0),
                reverse=True)
            primary = source_agents[0] if source_agents else None
            sources.append({
                'key': adapter.key,
                'label': dyn_label,
                'edition': adapter.edition,
                'accent': adapter.accent,
                'kind': dyn_kind,
                'runtime_channel': runtime_channel,
                'desktop_running': desktop_running,
                'cli_running': cli_running,
                'root': str(adapter.data_root),
                'running': running,
                'pids': list(proc.get('pids') or []),
                'main_pid': proc.get('main_pid'),
                'exe': proc.get('exe'),
                'session_count': len(source_agents),
                'running_sessions': sum(1 for item in source_agents if item['running']),
                'last_event_at': primary['last_event_at'] if primary else None,
                'active_session': primary['session_id'] if primary else None,
                'model': primary['model'] if primary else '—',
                'effort': primary.get('effort', '') if primary else '',
                'context_window': primary.get('context_window') if primary else None,
                'live_params': dict(primary.get('live_params') or {}) if primary else {},
                'status': primary['status'] if primary else ('idle' if running else 'offline'),
            })
        agents.sort(key=lambda item: (item['running'], item['last_event_at'] or 0),
                    reverse=True)
        events = []
        for item in agents:
            for event in item['events']:
                row = dict(event)
                row['agent'] = item['agent']
                row['agent_label'] = item['agent_label']
                row['agent_id'] = item['id']
                row['session_id'] = item['session_id']
                events.append(row)
        events.sort(key=lambda row: row.get('ts') or 0, reverse=True)
        return {
            'generated_at': now,
            'scan_seconds': self._scan_seconds,
            'sources': sources,
            'agents': agents,
            'events': events[:240],
            'totals': {
                'sources': len(sources),
                'running': sum(1 for source in sources if source['running']),
                'agents': len(agents),
                'live_agents': sum(1 for item in agents if item['running']),
                'tool_calls': sum(item['tool_calls'] for item in agents),
                'output_tokens': sum(item['output_tokens'] for item in agents),
            },
            'error': self._error,
        }

    def tool_calls(self, agent_id, category=None, limit=200):
        """Recent real tool calls for one live session, read-only.

        The dialog uses the same shape as the runtime-monitor calls so it can
        reuse the existing table.  Only names, targets, status and duration are
        exposed; no argument or result bodies are kept.
        """
        if not agent_id:
            return []
        with self._lock:
            for (adapter_key, _path), state in self._states.items():
                if f'{adapter_key}:{state.session_id}' != agent_id:
                    continue
                base = state.first_ts or 0
                rows = []
                seen = set()
                for call in list(state.tools)[-max(1, int(limit)):]:
                    fingerprint = (call.get('name'), call.get('detail'))
                    is_repeat = fingerprint in seen
                    seen.add(fingerprint)
                    if category and call.get('category') != category:
                        continue
                    start, end = call.get('start'), call.get('end')
                    status = call.get('status') or 'running'
                    rows.append({
                        'started': (start - base) if start else 0,
                        'name': call.get('name') or 'tool',
                        'detail': call.get('detail') or '',
                        'category': call.get('category') or 'other',
                        'category_label': CATEGORY_LABELS.get(
                            call.get('category'), '其他工具'),
                        'status': ('completed' if status == 'success' else
                                   'failed' if status == 'error' else 'running'),
                        'duration': (end - start) if end and start else None,
                        'repeat': is_repeat,
                        'no_effect': None,
                        'timeout': False,
                    })
                return rows
        return []

    def agent_snapshot(self, agent_key):
        for item in self.snapshot()['agents']:
            if item['agent'] == agent_key:
                return item
        return None


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Read-only desktop agent snapshot')
    parser.add_argument('--json', action='store_true', help='print raw JSON')
    parser.add_argument('--watch', type=float, default=0.0, help='refresh every N seconds')
    args = parser.parse_args(argv)
    service = LiveAgentService()
    service.refresh_once()
    while True:
        snap = service.snapshot()
        if args.json:
            print(json.dumps(snap, ensure_ascii=False, indent=2, default=str))
        else:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] "
                  f"sources={snap['totals']['running']}/{snap['totals']['sources']} "
                  f"live={snap['totals']['live_agents']}/{snap['totals']['agents']} "
                  f"tools={snap['totals']['tool_calls']} "
                  f"out={snap['totals']['output_tokens']}")
            for item in snap['agents']:
                print(f"  {item['agent_label']:<12} {item['status_text']:<8} "
                      f"{item['session_id'][:8]} {item['model']:<26} "
                      f"turns={item['turns']:<3} tools={item['tool_calls']:<3} "
                      f"out={item['output_tokens']:<7} {item['cwd']}")
        if args.watch <= 0:
            break
        time.sleep(args.watch)


if __name__ == '__main__':
    main()
