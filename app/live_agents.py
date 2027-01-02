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

import context_window_store as CWS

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


_TOOL_ENV_DATA_ROOTS: dict[str, tuple[tuple[str, str, str | None], ...]] = {
    # (env_var_name, path_suffix, sessions_subdir_override_or_None)
    'codex': (('CODEX_HOME', '', None),),
    'claude': (('CLAUDE_CONFIG_DIR', '', None),),
    'pi': (('PI_CODING_AGENT_DIR', '', 'sessions'),),
    'opencode': (('OPENCODE_DATA_DIR', '', ''), ('XDG_DATA_HOME', 'opencode', '')),
    'kimi': (('KIMI_SHARE_DIR', '', 'sessions'),),
    'dsh': (('DSH_HOME', '', 'sessions'),),
    'dsh-tauri': (('DSH_HOME', '', 'sessions'),),
    'dsh-tui': (('DSH_HOME', '', 'sessions'),),
    'gemini': (('GEMINI_CLI_HOME', '.gemini', 'tmp'),),
    'copilot': (('COPILOT_HOME', '', 'session-state'),),
    'goose': (('GOOSE_CONFIG_DIR', '', 'sessions'), ('XDG_CONFIG_HOME', 'goose', 'sessions')),
    'amp': (('XDG_CONFIG_HOME', 'amp', 'sessions'),),
    'crush': (('XDG_CONFIG_HOME', 'crush', 'sessions'),),
    'openclaw': (('OPENCLAW_STATE_DIR', '', 'sessions'),),
    'doubao': (('DOUBAO_USER_DATA_DIR', '', ''),),
}


def _expand_env_dir(raw: str) -> Path:
    text = os.path.expandvars(str(raw or '').strip().strip('"').strip("'"))
    if text.startswith('~/') or text.startswith('~\\'):
        return Path.home() / text[2:]
    return Path(text)


def _env_data_roots_for(key: str, default_subdir: str = '') -> list[tuple[Path, str]]:
    """Resolve user-configured data roots from AGENT_BENCH_<KEY>_ROOT or standard tool env vars."""
    out: list[tuple[Path, str]] = []
    bench_env = os.environ.get('AGENT_BENCH_' + key.upper().replace('-', '_') + '_ROOT', '').strip()
    if bench_env:
        out.append((_expand_env_dir(bench_env), default_subdir))
        return out
    for env_name, suffix, subdir_override in _TOOL_ENV_DATA_ROOTS.get(key, ()):
        raw = os.environ.get(env_name, '').strip()
        if not raw:
            continue
        base = _expand_env_dir(raw)
        if suffix:
            sub = base / suffix
            root_path = (sub if sub.is_dir() else base) if env_name == 'GEMINI_CLI_HOME' else sub
        else:
            root_path = base
        eff_subdir = default_subdir if subdir_override is None else subdir_override
        out.append((root_path, eff_subdir))
        # PI_CODING_AGENT_DIR usually points directly at <pi>/agent, but support <dir>/agent/sessions fallback too
        if key == 'pi' and eff_subdir == 'sessions' and (root_path / 'agent' / 'sessions').is_dir():
            out.append((root_path, os.path.join('agent', 'sessions')))
    return out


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
    allow_env_roots: bool = False

    @property
    def data_root(self):
        if self.root is not None:
            return Path(self.root)
        env_roots = _env_data_roots_for(self.key, self.sessions_subdir)
        if env_roots:
            return env_roots[0][0]
        return Path.home() / self.root_name

    @property
    def sessions_root(self):
        if self.root is None:
            env_roots = _env_data_roots_for(self.key, self.sessions_subdir)
            if env_roots:
                r, sub = env_roots[0]
                return r / sub if sub else r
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
    Adapter('workbuddy', 'WorkBuddy', ('WorkBuddy.exe', 'WorkBuddy-app.exe'), '.workbuddy', 'moss',
            edition='国内版', kind='Desktop'),
    Adapter('workbuddy-ai', 'WorkBuddy AI', ('WorkBuddyAI.exe', 'WorkBuddyAI-app.exe', 'WorkBuddy-AI-app.exe'), '.workbuddy-ai', 'teal',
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
        allow_env_roots=True,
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
    'failed': '任务失败',
    'timeout': '任务超时',
    'cancelled': '任务已取消',
    'completed': '任务已完成',
    'ended': '会话已结束',
    'offline': '进程未运行',
}

EVENT_LABEL = {
    'prompt': '用户输入',
    'response': '模型回复',
    'reasoning': '思考',
    'tool_start': '工具开始',
    'tool_end': '工具结束',
    'compact': '上下文压缩',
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
    iso = text.replace('Z', '+00:00')
    # Normalize RFC3339Nano timestamps (>6 fractional digits, e.g. .02018685+00:00)
    iso = re.sub(r'(\.\d{6})\d+', r'\1', iso)
    try:
        return datetime.fromisoformat(iso).timestamp()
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


# Client local model catalogs & config files are read-only and cached by mtime.
_PI_WINDOW_CACHE = {}
_PI_WINDOW_LOCK = threading.Lock()
_CATALOG_WINDOW_CACHE = {}

CONTEXT_WINDOW_SOURCE_LABELS = dict(CWS.SOURCE_LABELS)

CONTEXT_WINDOW_SOURCE_RANK = dict(CWS.SOURCE_RANK)


def _strip_model_prefix(model):
    raw = str(model or '').strip()
    if '/' in raw:
        raw = raw.split('/', 1)[1]
    if ':' in raw:
        raw = raw.split(':', 1)[1]
    return raw


def _parse_model_context_bracket(model):
    """Parse explicit user-selected window suffix in a model ID (e.g. 'claude-opus-4-6[1m]')."""
    raw = str(model or '').strip().lower()
    m = re.search(r'\[(\d+(?:\.\d+)?)\s*([km])\]', raw)
    if not m:
        return None
    num = float(m.group(1))
    mult = 1_000_000 if m.group(2) == 'm' else 1_000
    val = int(round(num * mult))
    return val if val >= 4_096 else None


def _strip_jsonc_comments(text):
    """Remove // and /* */ comments outside JSON strings (preserves https:// URLs)."""
    out = []
    i = 0
    n = len(text)
    in_str = False
    esc = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == '/' and i + 1 < n and text[i + 1] == '/':
            i += 2
            while i < n and text[i] not in '\r\n':
                i += 1
            continue
        if ch == '/' and i + 1 < n and text[i + 1] == '*':
            i += 2
            while i + 1 < n and not (text[i] == '*' and text[i + 1] == '/'):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return ''.join(out)


def _read_json_lenient(path):
    try:
        raw = Path(path).read_text(encoding='utf-8-sig')
    except OSError:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        try:
            cleaned = re.sub(r',(\s*[}\]])', r'\1', _strip_jsonc_comments(raw))
            return json.loads(cleaned)
        except ValueError:
            return {}


def _extract_dict_context_window(obj):
    if not isinstance(obj, dict):
        return None
    for key in ('contextWindow', 'context_window', 'model_context_window',
                'maxContextTokens', 'max_context_tokens', 'maxInputTokens',
                'max_input_tokens', 'max_context_size', 'autoCompactWindow',
                'autoCompactLimit', 'modelContextWindow'):
        win = _safe_int(obj.get(key))
        if win and win >= 4_096:
            return win
    lim = obj.get('limit')
    if isinstance(lim, dict):
        win = _safe_int(lim.get('context') or lim.get('contextWindow'))
        if win and win >= 4_096:
            return win
    return None


def _catalog_model_window(model):
    """Read context limit strictly from an actual fetched on-disk model-catalog.json."""
    if not model:
        return None
    needle = _strip_model_prefix(model).lower()
    raw_needle = str(model).strip().lower()
    if not needle:
        return None
    candidates = []
    bench_home = os.environ.get('AGENT_BENCH_HOME', '').strip()
    if bench_home:
        candidates.append(Path(bench_home).expanduser().resolve() / 'data' / 'model-catalog.json')
    local_cat = Path(__file__).resolve().parent / 'data' / 'model-catalog.json'
    if local_cat not in candidates:
        candidates.append(local_cat)
    for path in candidates:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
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
                ident = str(item.get('id') or '').strip().lower()
                win = _safe_int(
                    (item.get('limit') or {}).get('context')
                    or item.get('context_length')
                    or item.get('inputTokenLimit')
                    or item.get('contextWindow')
                )
                if ident and win and win >= 4_096:
                    mapping[ident] = win
                    stripped = _strip_model_prefix(ident).lower()
                    if stripped:
                        mapping.setdefault(stripped, win)
            cached = (mtime, mapping)
            _CATALOG_WINDOW_CACHE[str(path)] = cached
        hit = cached[1].get(raw_needle) or cached[1].get(needle)
        if hit:
            return hit
    return None


def _ollama_local_context_window(root, model):
    """Read real local num_ctx / context_length from Ollama manifest & blobs (zero network)."""
    if not model:
        return None
    raw = str(model).strip()
    if not raw or raw == '—':
        return None
    if ':' in raw:
        repo, tag = raw.rsplit(':', 1)
    else:
        repo, tag = raw, 'latest'
    if '/' not in repo:
        repo_paths = (Path('registry.ollama.ai') / 'library' / repo / tag, Path(repo) / tag)
    else:
        parts = repo.split('/')
        repo_paths = (
            Path('registry.ollama.ai').joinpath(*parts, tag),
            Path(*parts, tag),
        )
    manifests_root = Path(root) / 'models' / 'manifests'
    blobs_root = Path(root) / 'models' / 'blobs'
    manifest_path = None
    for rel in repo_paths:
        cand = manifests_root / rel
        if cand.is_file():
            manifest_path = cand
            break
    if manifest_path is None:
        return None
    try:
        mtime = manifest_path.stat().st_mtime
    except OSError:
        return None
    cache_key = ('ollama_manifest', str(manifest_path))
    with _PI_WINDOW_LOCK:
        entry = _PI_WINDOW_CACHE.get(cache_key)
        if entry is not None and entry[0] == mtime:
            return entry[1]
    ctx = None
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        manifest = {}
    if isinstance(manifest, dict):
        # 1) Explicit Modelfile PARAMETER num_ctx stored in params layer
        for layer in manifest.get('layers') or []:
            if not isinstance(layer, dict):
                continue
            if str(layer.get('mediaType') or '') == 'application/vnd.ollama.image.params':
                digest = str(layer.get('digest') or '').replace(':', '-')
                blob = blobs_root / digest if digest else None
                if blob and blob.is_file():
                    try:
                        params = json.loads(blob.read_text(encoding='utf-8-sig'))
                    except (OSError, ValueError):
                        params = {}
                    raw_ctx = params.get('num_ctx') if isinstance(params, dict) else None
                    if isinstance(raw_ctx, list) and raw_ctx:
                        raw_ctx = raw_ctx[-1]
                    val = _safe_int(raw_ctx)
                    if val and val >= 1024:
                        ctx = val
                        break
        # 2) Config blob metadata if present
        if ctx is None and isinstance(manifest.get('config'), dict):
            digest = str(manifest['config'].get('digest') or '').replace(':', '-')
            blob = blobs_root / digest if digest else None
            if blob and blob.is_file():
                try:
                    cfg = json.loads(blob.read_text(encoding='utf-8-sig'))
                except (OSError, ValueError):
                    cfg = {}
                val = _extract_dict_context_window(cfg)
                if val:
                    ctx = val
    with _PI_WINDOW_LOCK:
        _PI_WINDOW_CACHE[cache_key] = (mtime, ctx)
    return ctx


def _read_yaml_context_window(path):
    """Extract explicit contextWindow / context_window / maxContextTokens from a YAML file."""
    try:
        text = Path(path).read_text(encoding='utf-8-sig', errors='replace')
    except OSError:
        return None
    for pat in (
        r'(?im)^\s*(?:contextWindow|context_window|model_context_window|maxContextTokens|max_context_tokens|max_context_size)\s*:\s*(\d+)',
    ):
        m = re.search(pat, text)
        if m:
            val = _safe_int(m.group(1))
            if val and val >= 4_096:
                return val
    return None


def _local_config_model_window(adapter, model):
    """Read real context window strictly from the client's own local config files."""
    if not model or str(model).strip() == '—' or adapter is None:
        return None
    root = adapter.data_root
    akey = getattr(adapter, 'key', '')
    raw_needle = str(model).strip().lower()
    needle = _strip_model_prefix(model).lower()
    if akey in ('pi', 'step'):
        return pi_model_window(root, model)
    if akey == 'ollama':
        return _ollama_local_context_window(root, model)
    if akey == 'claude':
        bracket_win = _parse_model_context_bracket(model)
        if bracket_win:
            return bracket_win

    # Gather candidate config files with mtime fingerprint for safe cache invalidation
    if akey == 'kimi':
        paths = (root / 'config.toml',)
    elif akey == 'codex':
        paths = (root / 'config.toml',)
    elif akey in ('workbuddy', 'workbuddy-ai', 'codebuddy'):
        paths = (root / 'models.json', root / 'settings.json')
    elif akey == 'qoder':
        paths = (root / 'settings.json',)
    elif akey == 'claude':
        paths = (root / 'settings.json', root / 'settings.local.json')
    elif akey in ('opencode', 'phanthy'):
        cand = [root / 'opencode.json', root / 'opencode.jsonc']
        if adapter.root is None:
            cand.extend([
                Path.home() / '.config' / 'opencode' / 'opencode.json',
                Path.home() / '.config' / 'opencode' / 'opencode.jsonc',
            ])
        paths = tuple(cand)
    elif akey == 'antigravity':
        paths = (
            root / 'settings.json',
            root / 'config.json',
            root.parent / 'config' / 'config.json',
        )
    elif akey in ('dsh', 'dsh-tauri', 'dsh-tui'):
        paths = (root / 'settings.yaml', root / 'settings.yaml.imported')
    else:
        paths = (
            root / 'models.json',
            root / 'settings.json',
            root / 'config.json',
            root / 'config.toml',
            root / 'v2' / 'provider_config.json',
            root / 'v2' / 'setting.json',
        )

    existing = []
    stamp = []
    for p in paths:
        try:
            st = p.stat()
            existing.append(p)
            stamp.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    if not existing:
        return None
    stamp_key = tuple(stamp)
    cache_key = (akey, str(root))
    with _PI_WINDOW_LOCK:
        entry = _PI_WINDOW_CACHE.get(cache_key)
        if entry is None or entry[0] != stamp_key:
            windows = {}
            explicit_default = None
            if akey == 'kimi':
                try:
                    raw_toml = existing[0].read_text(encoding='utf-8-sig', errors='replace')
                except OSError:
                    raw_toml = ''
                cur_alias = ''
                cur_model = ''
                cur_ctx = None
                def _flush_kimi():
                    if cur_ctx:
                        if cur_model:
                            windows[_strip_model_prefix(cur_model).lower()] = cur_ctx
                            windows[cur_model.lower()] = cur_ctx
                        if cur_alias:
                            windows[_strip_model_prefix(cur_alias).lower()] = cur_ctx
                            windows[cur_alias.lower()] = cur_ctx
                for line in raw_toml.splitlines():
                    s = line.strip()
                    if s.startswith('['):
                        _flush_kimi()
                        cur_alias = cur_model = ''
                        cur_ctx = None
                        m_hdr = re.match(r'^\[models\."?([^"\]]+)"?\]', s)
                        if m_hdr:
                            cur_alias = m_hdr.group(1)
                    elif cur_alias:
                        if s.startswith('model ='):
                            cur_model = s.split('=', 1)[1].strip().strip('"\'')
                        elif s.startswith('max_context_size ='):
                            cur_ctx = _safe_int(s.split('=', 1)[1].strip())
                _flush_kimi()
            elif akey == 'codex':
                try:
                    raw_toml = existing[0].read_text(encoding='utf-8-sig', errors='replace')
                except OSError:
                    raw_toml = ''
                cfg_model = ''
                top_ctx = None
                compact_ctx = None
                in_section = False
                for line in raw_toml.splitlines():
                    s = line.split('#', 1)[0].strip()
                    if not s:
                        continue
                    if s.startswith('['):
                        in_section = True
                        continue
                    if not in_section and '=' in s:
                        k, v = [part.strip() for part in s.split('=', 1)]
                        if k == 'model':
                            cfg_model = v.strip('"\'')
                        elif k == 'model_context_window':
                            val = _safe_int(v.strip('"\''))
                            if val and val >= 4_096:
                                top_ctx = val
                        elif k == 'model_auto_compact_token_limit':
                            val = _safe_int(v.strip('"\''))
                            if val and val >= 4_096:
                                compact_ctx = val
                chosen = top_ctx or compact_ctx
                if chosen:
                    explicit_default = chosen
                    if cfg_model:
                        windows[cfg_model.lower()] = chosen
                        windows[_strip_model_prefix(cfg_model).lower()] = chosen
            elif akey in ('workbuddy', 'workbuddy-ai', 'codebuddy'):
                for p in existing:
                    data = _read_json_lenient(p)
                    if p.name == 'models.json':
                        items = data if isinstance(data, list) else (data.get('models') if isinstance(data, dict) else [])
                        for item in items or []:
                            if isinstance(item, dict):
                                ident = _strip_model_prefix(item.get('id')).lower()
                                win = _safe_int(item.get('maxInputTokens') or item.get('contextWindow'))
                                if ident and win:
                                    windows[ident] = win
                    elif isinstance(data, dict):
                        win = _extract_dict_context_window(data)
                        if win:
                            explicit_default = win
            elif akey == 'qoder':
                data = _read_json_lenient(existing[0])
                if isinstance(data, dict):
                    for prov in (data.get('providers') or {}).values():
                        if not isinstance(prov, dict):
                            continue
                        for item in prov.get('models') or []:
                            if isinstance(item, dict):
                                ident = _strip_model_prefix(item.get('model') or item.get('id')).lower()
                                win = _safe_int(item.get('contextWindow') or item.get('maxInputTokens'))
                                if ident and win:
                                    windows[ident] = win
            elif akey == 'claude':
                # Base settings.json first, then settings.local.json overrides it.
                for p in existing:
                    data = _read_json_lenient(p)
                    if not isinstance(data, dict):
                        continue
                    env = data.get('env') or {}
                    env_win = _safe_int(env.get('CLAUDE_CODE_MAX_CONTEXT_TOKENS'))
                    if env_win and env_win >= 4_096:
                        explicit_default = env_win
                    cfg_win = _extract_dict_context_window(data)
                    if cfg_win and not env_win:
                        explicit_default = explicit_default or cfg_win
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
            elif akey in ('opencode', 'phanthy'):
                for p in existing:
                    data = _read_json_lenient(p)
                    if not isinstance(data, dict):
                        continue
                    top_win = _extract_dict_context_window(data)
                    if top_win and explicit_default is None:
                        explicit_default = top_win
                    provs = data.get('provider') or data.get('providers') or {}
                    if isinstance(provs, dict):
                        for prov_key, prov in provs.items():
                            if not isinstance(prov, dict):
                                continue
                            models_obj = prov.get('models')
                            if isinstance(models_obj, dict):
                                for mid, mcfg in models_obj.items():
                                    if not isinstance(mcfg, dict):
                                        continue
                                    win = _extract_dict_context_window(mcfg)
                                    if win:
                                        full_id = f'{prov_key}/{mid}'.lower()
                                        windows.setdefault(full_id, win)
                                        windows.setdefault(str(mid).lower(), win)
                                        windows.setdefault(_strip_model_prefix(mid).lower(), win)
                            elif isinstance(models_obj, list):
                                for mcfg in models_obj:
                                    if not isinstance(mcfg, dict):
                                        continue
                                    mid = str(mcfg.get('id') or mcfg.get('model') or '').strip()
                                    win = _extract_dict_context_window(mcfg)
                                    if mid and win:
                                        windows.setdefault(mid.lower(), win)
                                        windows.setdefault(_strip_model_prefix(mid).lower(), win)
            elif akey == 'antigravity':
                for p in existing:
                    data = _read_json_lenient(p)
                    if not isinstance(data, dict):
                        continue
                    us = data.get('userSettings') if isinstance(data.get('userSettings'), dict) else {}
                    win = _extract_dict_context_window(us) or _extract_dict_context_window(data)
                    if win and explicit_default is None:
                        explicit_default = win
                    for container in (data.get('models'), us.get('models')):
                        if isinstance(container, dict):
                            for mid, mcfg in container.items():
                                mwin = _extract_dict_context_window(mcfg) if isinstance(mcfg, dict) else _safe_int(mcfg)
                                if mwin and mwin >= 4_096:
                                    windows.setdefault(str(mid).lower(), mwin)
                                    windows.setdefault(_strip_model_prefix(mid).lower(), mwin)
                        elif isinstance(container, list):
                            for mcfg in container:
                                if isinstance(mcfg, dict):
                                    mid = str(mcfg.get('id') or mcfg.get('model') or '').strip()
                                    mwin = _extract_dict_context_window(mcfg)
                                    if mid and mwin:
                                        windows.setdefault(mid.lower(), mwin)
                                        windows.setdefault(_strip_model_prefix(mid).lower(), mwin)
            elif akey in ('dsh', 'dsh-tauri', 'dsh-tui'):
                for p in existing:
                    win = _read_yaml_context_window(p)
                    if win:
                        explicit_default = win
                        break
            else:
                for p in existing:
                    if p.suffix.lower() == '.toml':
                        try:
                            raw_t = p.read_text(encoding='utf-8-sig', errors='replace')
                        except OSError:
                            raw_t = ''
                        m_c = re.search(r'(?im)^\s*(?:model_context_window|context_window|max_context_size)\s*=\s*(\d+)', raw_t)
                        if m_c:
                            val = _safe_int(m_c.group(1))
                            if val and val >= 4_096 and explicit_default is None:
                                explicit_default = val
                        continue
                    data = _read_json_lenient(p)
                    if isinstance(data, list):
                        for item in data:
                            if isinstance(item, dict):
                                ident = _strip_model_prefix(item.get('id') or item.get('model')).lower()
                                win = _extract_dict_context_window(item)
                                if ident and win:
                                    windows.setdefault(ident, win)
                    elif isinstance(data, dict):
                        win = _extract_dict_context_window(data)
                        if win and explicit_default is None:
                            explicit_default = win
                        cfg_obj = data.get('config')
                        if isinstance(cfg_obj, dict):
                            cwin = _extract_dict_context_window(cfg_obj)
                            if cwin and explicit_default is None:
                                explicit_default = cwin
                        for item in (data.get('models') if isinstance(data.get('models'), list) else []):
                            if isinstance(item, dict):
                                ident = _strip_model_prefix(item.get('id') or item.get('model')).lower()
                                mwin = _extract_dict_context_window(item)
                                if ident and mwin:
                                    windows.setdefault(ident, mwin)
            if explicit_default:
                windows['__explicit__'] = explicit_default
            entry = (stamp_key, windows)
            _PI_WINDOW_CACHE[cache_key] = entry
        windows = entry[1]
    # For Claude, explicit CLAUDE_CODE_MAX_CONTEXT_TOKENS takes precedence over static modelPicker descriptions.
    if akey == 'claude' and windows.get('__explicit__'):
        return windows['__explicit__']
    return windows.get(raw_needle) or windows.get(needle) or windows.get('__explicit__')


def _parse_context_override(raw, base_window=None):
    """Parse an explicit token count ('524288', '512k', '1m') or percentage ('100%') against a real base window."""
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
        if val >= 4_096:
            return val
    return None


def _env_context_window(adapter, model, base_window=None):
    """Read explicit environment-variable context limits set for the client."""
    akey = getattr(adapter, 'key', '') if adapter is not None else ''
    if akey == 'antigravity':
        return _parse_context_override(os.environ.get('AGY_CLI_AUTO_COMPACT_OVERRIDE'), base_window)
    if akey == 'ollama':
        return _parse_context_override(os.environ.get('OLLAMA_CONTEXT_LENGTH'), base_window)
    if akey == 'claude':
        return _parse_context_override(os.environ.get('CLAUDE_CODE_MAX_CONTEXT_TOKENS'), base_window)
    if akey == 'codex':
        return _parse_context_override(os.environ.get('CODEX_MODEL_CONTEXT_WINDOW'), base_window)
    return None


def resolve_context_window(
    adapter,
    model,
    *,
    cwd=None,
    cmdline_window=None,
    ctx_store=None,
    endpoint=None,
    allow_runtime=False,
    current_input=0,
    provider='',
):
    """Resolve real context window & provenance strictly from verified local/runtime/observed signals.

    Never fabricates a limit from hardcoded per-model or per-adapter lookup tables.
    Returns ``(window_int_or_None, source_key)``.
    """
    if not model or str(model).strip() == '—':
        return None, 'unknown'
    akey = getattr(adapter, 'key', '') if adapter is not None else ''
    data_root = getattr(adapter, 'data_root', None) if adapter is not None else None
    allow_user_cache = getattr(adapter, 'root', None) is None if adapter is not None else False

    cmd_win = CWS._safe_window_int(cmdline_window)
    if cmd_win:
        return cmd_win, 'runtime'

    if allow_runtime and (akey == 'ollama' or (endpoint and CWS._is_loopback_url(endpoint))):
        rt_win, _rt_detail = CWS.query_local_runtime_window(akey, model, endpoint=endpoint)
        if rt_win:
            return rt_win, 'runtime'

    proj_win = CWS.read_project_context_window(akey, cwd, model) if cwd else None
    cfg_win = _local_config_model_window(adapter, model)
    if not cfg_win and akey in ('opencode', 'phanthy'):
        cfg_win = CWS.read_opencode_local_catalog_window(
            data_root, model, provider=provider, allow_user_cache=allow_user_cache,
        )
    cat_win = _catalog_model_window(model)
    stored_win, stored_src, _stored_meta = (
        ctx_store.resolve_stored(akey, model, endpoint_url=endpoint, current_input=current_input)
        if ctx_store is not None
        else (None, 'unknown', {})
    )

    base_for_env = proj_win or cfg_win or cat_win or stored_win
    env_win = _env_context_window(adapter, model, base_window=base_for_env)

    candidates = []
    if env_win:
        candidates.append((CONTEXT_WINDOW_SOURCE_RANK['env'], 10, env_win, 'env'))
    if proj_win:
        candidates.append((CONTEXT_WINDOW_SOURCE_RANK['config'], 9, proj_win, 'config'))
    if cfg_win:
        candidates.append((CONTEXT_WINDOW_SOURCE_RANK['config'], 8, cfg_win, 'config'))
    if stored_win and stored_src != 'unknown':
        tie = 7 if stored_src in ('probed', 'error_limit') else (6 if stored_src == 'user_override' else 5)
        candidates.append((CONTEXT_WINDOW_SOURCE_RANK.get(stored_src, 0), tie, stored_win, stored_src))
    if cat_win:
        candidates.append((CONTEXT_WINDOW_SOURCE_RANK['endpoint'], 4, cat_win, 'endpoint'))

    if not candidates:
        return None, 'unknown'
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, _, best_win, best_src = candidates[0]
    return best_win, best_src


def inspect_context_window_provenance(
    adapter,
    model,
    *,
    session_state=None,
    cwd=None,
    cmdline_window=None,
    ctx_store=None,
    endpoint=None,
    allow_runtime=False,
    provider='',
):
    """Build a transparent 7-layer provenance report for the Context Window Calibration UI."""
    akey = getattr(adapter, 'key', '') if adapter is not None else ''
    data_root = getattr(adapter, 'data_root', None) if adapter is not None else None
    allow_user_cache = getattr(adapter, 'root', None) is None if adapter is not None else False
    model_str = str(model or '').strip()

    log_win = None
    cur_input = 0
    if isinstance(session_state, dict):
        cur_input = int(session_state.get('last_input_tokens') or 0)
        if session_state.get('context_window_source') == 'log' and session_state.get('context_window'):
            log_win = int(session_state['context_window'])
    elif session_state is not None:
        cur_input = int(max(getattr(session_state, 'last_input_tokens', 0), getattr(session_state, '_model_peak_input', 0)))
        if getattr(session_state, '_explicit_context_window', False) and getattr(session_state, 'context_window', None):
            log_win = int(session_state.context_window)

    cmd_win = CWS._safe_window_int(cmdline_window)
    rt_win, rt_detail = (
        CWS.query_local_runtime_window(akey, model_str, endpoint=endpoint)
        if (allow_runtime and model_str and model_str != '—' and (akey == 'ollama' or (endpoint and CWS._is_loopback_url(endpoint))))
        else (None, '')
    )
    runtime_win = cmd_win or rt_win
    runtime_note = (
        f'进程命令行参数指定 {cmd_win:,}' if cmd_win
        else (f'{rt_detail}（{rt_win:,}）' if rt_win else ('本机未检测到活跃本地推理运行态或进程参数' if akey == 'ollama' or endpoint else '当前客户端启动参数未携带窗口上限'))
    )

    proj_win = CWS.read_project_context_window(akey, cwd, model_str) if (cwd and model_str and model_str != '—') else None
    cfg_win = _local_config_model_window(adapter, model_str) if (model_str and model_str != '—') else None
    if not cfg_win and akey in ('opencode', 'phanthy') and model_str and model_str != '—':
        cfg_win = CWS.read_opencode_local_catalog_window(
            data_root, model_str, provider=provider, allow_user_cache=allow_user_cache,
        )
    cat_win = _catalog_model_window(model_str) if (model_str and model_str != '—') else None

    stored_win, stored_src, meta = (
        ctx_store.resolve_stored(akey, model_str, endpoint_url=endpoint, current_input=cur_input)
        if (ctx_store is not None and model_str and model_str != '—')
        else (None, 'unknown', {'peakInputTokens': cur_input})
    )
    base_for_env = proj_win or cfg_win or cat_win or stored_win
    env_win = _env_context_window(adapter, model_str, base_window=base_for_env) if (model_str and model_str != '—') else None

    if log_win:
        resolved_win, resolved_src = log_win, 'log'
    else:
        resolved_win, resolved_src = resolve_context_window(
            adapter, model_str, cwd=cwd, cmdline_window=cmdline_window,
            ctx_store=ctx_store, endpoint=endpoint, allow_runtime=allow_runtime,
            current_input=cur_input, provider=provider,
        )

    eff_ep_win = meta.get('endpointWindow') or cat_win
    eff_ep_host = meta.get('endpointScope') or meta.get('endpointHost') or ('model-catalog.json' if cat_win else '')
    ep_stale_win = meta.get('endpointStaleWindow')
    ep_status = str(meta.get('endpointStatus') or '')
    ep_stale_note = str(meta.get('endpointStaleNote') or '旧值待核')
    peak_tokens = max(int(meta.get('peakInputTokens') or 0), cur_input)

    layers = [
        {
            'key': 'log',
            'label': '日志直接上报',
            'value': log_win,
            'matched': bool(log_win),
            'active': resolved_src == 'log',
            'detail': f'会话日志直接携带上限 {log_win:,}' if log_win else '该客户端会话日志未包含上下文上限字段',
        },
        {
            'key': 'runtime',
            'label': '运行态与进程参数',
            'value': runtime_win,
            'matched': bool(runtime_win),
            'active': resolved_src == 'runtime',
            'detail': runtime_note,
        },
        {
            'key': 'config',
            'label': '环境变量与本地配置',
            'value': env_win or proj_win or cfg_win,
            'matched': bool(env_win or proj_win or cfg_win),
            'active': resolved_src in ('env', 'config'),
            'detail': (
                f'命中环境变量设置 {env_win:,}' if env_win
                else (f'命中项目工作区配置 {proj_win:,}' if proj_win
                      else (f'命中客户端本地配置/缓存 {cfg_win:,}' if cfg_win
                            else '客户端默认配置与环境变量未显式设置上下文上限'))
            ),
        },
        {
            'key': 'error_limit',
            'label': '超限报错 / 主动实测',
            'value': meta.get('probedWindow') or meta.get('errorWindow'),
            'matched': bool(meta.get('probedWindow') or meta.get('errorWindow')),
            'active': resolved_src in ('probed', 'error_limit'),
            'detail': (
                f'主动探测实测 {meta["probedWindow"]:,}' if meta.get('probedWindow')
                else (f'从历史 400 超限报错提取 {meta["errorWindow"]:,}' if meta.get('errorWindow')
                      else '尚未观测到上游上下文超限报错或主动实测记录')
            ),
        },
        {
            'key': 'endpoint',
            'label': '接口 /models 目录',
            'value': eff_ep_win,
            'matched': bool(eff_ep_win),
            'active': resolved_src == 'endpoint',
            'detail': (
                f'来自接口目录（{eff_ep_host}）：{eff_ep_win:,}' if eff_ep_win
                else (
                    f'旧值待核（上次目录记录 {ep_stale_win:,}；{ep_stale_note}，不作为当前实测上限）'
                    if ep_stale_win and ep_status in ('stale_failed', 'incomplete')
                    else ('该客户端未配置开放 HTTP 端点目录，或目录未返回 context_length' if not endpoint
                          else '尚未拉取该端点的 /models 元数据目录')
                )
            ),
        },
        {
            'key': 'compaction',
            'label': '历史自动压缩观测',
            'value': meta.get('compactWindow'),
            'matched': bool(meta.get('compactWindow')),
            'active': resolved_src == 'compaction',
            'detail': (
                f'跨会话观测到自动压缩触发点 {meta["compactWindow"]:,}（累计 {meta.get("compactSamples", 1)} 次）'
                if meta.get('compactWindow')
                else (f'尚未触发自动压缩；本机历史会话实测安全峰值 ≥ {peak_tokens:,}' if peak_tokens > 0
                      else '尚未观测到压缩事件')
            ),
        },
        {
            'key': 'user_override',
            'label': '用户手动校准',
            'value': meta.get('overrideWindow'),
            'matched': bool(meta.get('overrideWindow')),
            'active': resolved_src == 'user_override',
            'detail': (
                f'已保存手动校准 {meta["overrideWindow"]:,}' + (f'（{meta["overrideNote"]}）' if meta.get('overrideNote') else '')
                if meta.get('overrideWindow')
                else '未设置手动校准（可在下方填入已知容量，优先级低于日志与本地配置）'
            ),
        },
    ]

    return {
        'agent': akey,
        'model': model_str,
        'resolvedWindow': resolved_win,
        'resolvedSource': resolved_src,
        'resolvedLabel': CWS.source_label(resolved_src),
        'semantic': CWS.source_semantic(resolved_src),
        'observedPeakInput': peak_tokens or None,
        'overrideWindow': meta.get('overrideWindow'),
        'overrideNote': meta.get('overrideNote') or '',
        'endpoint': endpoint or '',
        'layers': layers,
    }


def infer_context_window(adapter, model):
    """Backwards-compatible wrapper returning only the real resolved context window (or None)."""
    win, _src = resolve_context_window(adapter, model)
    return win


def pi_model_window(root, model):
    if not model:
        return None
    root_path = Path(root)
    candidates = (
        root_path / 'agent' / 'models-store.json',
        root_path / 'models-store.json',
        root_path / 'agent' / 'models.json',
        root_path / 'models.json',
    )
    needle = _strip_model_prefix(model).lower()
    raw_needle = str(model).lower()
    for path in candidates:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        key = str(path)
        with _PI_WINDOW_LOCK:
            entry = _PI_WINDOW_CACHE.get(key)
            if entry is None or entry[0] != mtime:
                windows = {}
                try:
                    data = json.loads(path.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    data = {}
                blocks = []
                if isinstance(data, dict):
                    if isinstance(data.get('providers'), dict):
                        blocks.extend(data['providers'].values())
                    blocks.extend(data.values())
                for block in blocks:
                    models = block.get('models') if isinstance(block, dict) else None
                    for item in models or []:
                        if not isinstance(item, dict):
                            continue
                        ident = str(item.get('id') or '').lower()
                        window = _safe_int(item.get('contextWindow'))
                        if ident and window:
                            windows[ident] = window
                            stripped = _strip_model_prefix(ident).lower()
                            if stripped:
                                windows.setdefault(stripped, window)
                entry = (mtime, windows)
                _PI_WINDOW_CACHE[key] = entry
            windows = entry[1]
        hit = windows.get(raw_needle) or windows.get(needle)
        if hit:
            return hit
    return None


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
    'workbuddy.exe', 'workbuddy-app.exe', 'workbuddyai.exe', 'workbuddyai-app.exe', 'workbuddy-ai-app.exe', 'zcode.exe', 'trae cn.exe',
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


_SCRIPT_HOST_NAMES = frozenset({'node.exe', 'node', 'bun.exe', 'bun', 'deno.exe', 'deno'})
_SCRIPT_CLI_SIGNATURES: dict[str, tuple[str, ...]] = {
    'pi': ('pi-coding-agent', '@mariozechner/pi', '/ai-cli-npm/pi', '/pi/dist/cli'),
    'claude': ('@anthropic-ai/claude-code', '/claude-code/'),
    'dsh': ('@deepseek-ai/dsh', '/cli/dsh/', '/dsh/bin/'),
    'dsh-tui': ('dsh-tui', '@deepseek-ai/dsh-tui'),
    'qoder': ('@qoder-ai/', 'qodercli'),
    'gemini': ('@google/gemini-cli', 'gemini-cli'),
    'cline': ('/cline/', '@cline/'),
    'qwen': ('@qwen-code/', 'qwen-code'),
    'minimax': ('minimax-code', '/mcode/', 'mcode-cli'),
    'amp': ('@sourcegraph/amp', '/amp-cli/'),
    'copilot': ('@github/copilot', 'copilot-cli'),
    'crush': ('@charmland/crush', '/crush/'),
    'openclaw': ('openclaw',),
    'auggie': ('@augmentcode/', 'auggie'),
    'trae-cn': ('trae-agent', 'traecli'),
    'opencode': ('opencode-ai', 'opencode-cli'),
    'codebuddy': ('codebuddy-code', '@tencent-ai/codebuddy', '/cli/bin/codebuddy'),
    'zcode': ('zcode.cjs', '/zcode/'),
    'step': ('stepcode',),
    'cursor': ('cursor-agent',),
}
_AGENT_BENCH_HELPER_SCRIPTS = ('cli_metadata.cjs', 'qoder_readiness.mjs', 'qoder_runner.mjs')


def _match_script_host_adapters(adapters, cmdline):
    """Match a node.exe/bun.exe/deno.exe process to specific CLI adapters via its script path."""
    if not cmdline or len(cmdline) < 2:
        return []
    script_args = []
    for arg in cmdline[1:]:
        s = str(arg or '').strip()
        if not s or s.startswith('-'):
            continue
        norm = s.replace('\\', '/').lower()
        if any(h in norm for h in _AGENT_BENCH_HELPER_SCRIPTS):
            return []
        script_args.append((s, norm))
    if not script_args:
        return []
    for arg in cmdline[1:]:
        if str(arg or '').lower().startswith(_ELECTRON_CHILD_FLAGS):
            return []
    matches = []
    for adapter in adapters:
        sigs = _SCRIPT_CLI_SIGNATURES.get(adapter.key, ())
        if not sigs:
            continue
        for raw_arg, norm_arg in script_args:
            if any(sig in norm_arg for sig in sigs):
                matches.append((adapter, raw_arg))
                break
    return matches


def _extract_user_data_dir(cmdline):
    """Extract Chromium/Electron --user-data-dir path from a process command line."""
    args = list(cmdline or ())
    for idx, raw in enumerate(args):
        s = str(raw or '').strip().strip('"').strip("'")
        low = s.lower()
        if low.startswith('--user-data-dir='):
            val = s.split('=', 1)[1].strip().strip('"').strip("'")
            if val:
                return val
        elif low == '--user-data-dir' and idx + 1 < len(args):
            val = str(args[idx + 1] or '').strip().strip('"').strip("'")
            if val:
                return val
    return ''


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
                           'session_ids': set(), 'user_data_dirs': [],
                           'cmdline_window': None} for adapter in adapters}
    try:
        iterator = psutil.process_iter(['pid', 'name', 'cmdline', 'create_time', 'exe'])
    except Exception:
        return found
    for proc in iterator:
        try:
            info = proc.info
            name = (info.get('name') or '').lower()
            candidates = wanted.get(name)
            cmdline = info.get('cmdline') or []
            script_matches = []
            if not candidates and name in _SCRIPT_HOST_NAMES:
                script_matches = _match_script_host_adapters(adapters, cmdline)
                if not script_matches:
                    continue
            elif not candidates:
                continue
            exe = info.get('exe') or _pid_exe_path(info.get('pid'))
            joined = ' '.join(cmdline)
            udd = _extract_user_data_dir(cmdline)
            if script_matches:
                for adapter, script_arg in script_matches:
                    if not _matches_process_exe(adapter, script_arg, cmdline):
                        continue
                    entry = found[adapter.key]
                    entry['running'] = True
                    entry['pids'].append(info.get('pid'))
                    if script_arg and script_arg not in entry['exes']:
                        entry['exes'].append(script_arg)
                    if udd and udd not in entry['user_data_dirs']:
                        entry['user_data_dirs'].append(udd)
                    cmd_win = CWS.extract_cmdline_context_window(adapter.key, cmdline)
                    if cmd_win and not entry.get('cmdline_window'):
                        entry['cmdline_window'] = cmd_win
                    for match in _SESSION_ID.findall(joined):
                        entry['session_ids'].add(match.lower())
                    if entry['main_pid'] is None or (info.get('pid') or 0) < entry['main_pid']:
                        entry['main_pid'] = info.get('pid')
                        entry['exe'] = script_arg or exe or entry['exe']
                        started = info.get('create_time')
                        if started and (entry['started_at'] is None or started < entry['started_at']):
                            entry['started_at'] = started
                continue
            for adapter in candidates:
                if not _matches_process_exe(adapter, exe, cmdline):
                    continue
                entry = found[adapter.key]
                entry['running'] = True
                entry['pids'].append(info.get('pid'))
                if exe and exe not in entry['exes']:
                    entry['exes'].append(exe)
                if udd and udd not in entry['user_data_dirs']:
                    entry['user_data_dirs'].append(udd)
                cmd_win = CWS.extract_cmdline_context_window(adapter.key, cmdline)
                if cmd_win and not entry.get('cmdline_window'):
                    entry['cmdline_window'] = cmd_win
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
                           'session_ids': set(), 'user_data_dirs': [],
                           'cmdline_window': None} for adapter in adapters}
    pid_cache = {}
    for adapter in adapters:
        for name in adapter.process_names:
            key_name = name.lower()
            if key_name not in pid_cache:
                pids = []
                try:
                    result = subprocess.run(
                        ['tasklist.exe', '/FI', f'IMAGENAME eq {name}', '/FO', 'CSV', '/NH'],
                        capture_output=True, text=True, errors='replace', timeout=6,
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
    if low == 'trajectory.jsonl':
        # <profile>/.doubao/agent_mode/workspace/.sessions/<session_id>/agents/<agent_id>/system/trajectory.jsonl
        parts = path.parts
        sess_id = ''
        agent_id = ''
        profile = ''
        for idx, part in enumerate(parts):
            pl = part.lower()
            if pl == '.sessions' and idx + 1 < len(parts):
                sess_id = parts[idx + 1]
            elif pl == 'agents' and idx + 1 < len(parts):
                agent_id = parts[idx + 1]
            elif pl == '.doubao' and idx >= 1:
                profile = parts[idx - 1]
        if sess_id:
            is_main = True
            assign_path = path.parent / 'assignment.md'
            if assign_path.is_file():
                try:
                    head = assign_path.read_text(encoding='utf-8', errors='replace')[:1024]
                    m_role = re.search(r'(?im)^-\s*Role:\s*(\S+)', head)
                    if m_role and m_role.group(1).strip().lower() != 'main':
                        is_main = False
                except OSError:
                    pass
            elif agent_id and not agent_id.lower().startswith('m_'):
                try:
                    siblings = [p for p in path.parent.parent.parent.iterdir() if p.is_dir()]
                    if len(siblings) > 1:
                        is_main = False
                except OSError:
                    pass
            sid = sess_id.lower() if (is_main or not agent_id) else f'{sess_id}:{agent_id}'.lower()
            return sid, profile or 'Doubao Work'
    if low == 'events.jsonl':
        # session-state/<uuid>/events.jsonl (Copilot CLI)
        parent = path.parent.name.lower()
        if parent and path.parent != base:
            return parent, base.name
    if low == 'wire.jsonl':
        # sessions/wd_<slug>/session_<uuid>/agents/main/wire.jsonl (Kimi Code)
        try:
            rel = path.relative_to(base).parts
            if len(rel) >= 2:
                sid = rel[1].lower()
                if sid.startswith('session_'):
                    sid = sid[len('session_'):]
                return sid, rel[0]
        except ValueError:
            pass
    if low == 'messages.jsonl':
        # v2/sessions/YYYY/MM/DD/<time>-session_<id>/messages.jsonl (MiniMax Code)
        parent = path.parent.name
        if 'session_' in parent:
            return parent.split('session_', 1)[1].lower(), parent
        if parent and path.parent != base:
            return parent.lower(), path.parent.parent.name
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
                    session_id = (project.name.lower() if entry.name.lower() == 'events.jsonl'
                                  else entry.name[:-6].lower())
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


# ---------------------------------------------------------- Doubao Work sidecars
_DOUBAO_SIDECAR_LOCK = threading.Lock()
_DOUBAO_ASSIGN_CACHE = {}
_DOUBAO_INFRA_CACHE = {}
_DOUBAO_FRONTEND_CACHE = {}
_DOUBAO_INFRA_INVOKE_RE = re.compile(
    r'^\[([^\]]+)\].*?agent_infra invoke,\s*method=([^,\s]+),\s*sdk_call_id=(\{.*?\}),\s*task_id=(\d+)'
)
_DOUBAO_INFRA_RESULT_RE = re.compile(
    r'^\[([^\]]+)\].*?agent_infra invoke result,\s*task_id=(\d+),.*?\bok=(true|false)'
)
_DOUBAO_CHROMIUM_TS_RE = re.compile(
    r'^\[\d+:\d+:(\d{2})(\d{2})/(\d{2})(\d{2})(\d{2})\.(\d{3}):'
)


def _doubao_find_user_data_dir(traj_path):
    """Locate <User Data> root from any <User Data>/<Profile>/.doubao/.../trajectory.jsonl."""
    p = Path(traj_path)
    for parent in p.parents:
        if parent.name.lower() == '.doubao':
            profile_dir = parent.parent
            if profile_dir and profile_dir.parent and profile_dir.parent != profile_dir:
                return profile_dir.parent
            return profile_dir
    return None


def _doubao_parse_assignment(traj_path):
    """Parse sibling assignment.md for Created timestamp, Role, and per-turn timestamps."""
    assign_path = Path(traj_path).parent / 'assignment.md'
    try:
        st = assign_path.stat()
    except OSError:
        return {}
    key = str(assign_path)
    sig = (st.st_mtime, st.st_size)
    with _DOUBAO_SIDECAR_LOCK:
        cached = _DOUBAO_ASSIGN_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1]
    try:
        text = assign_path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return {}
    created_ts = None
    m_created = re.search(r'(?im)^-\s*Created:\s*(\S+)', text)
    if m_created:
        created_ts = to_epoch(m_created.group(1))
    role = ''
    m_role = re.search(r'(?im)^-\s*Role:\s*(\S+)', text)
    if m_role:
        role = m_role.group(1).strip().lower()
    turns = []
    matches = list(re.finditer(r'(?m)^##\s*\[([^\]]+)\][^\n]*\n?', text))
    for i, m in enumerate(matches):
        t_ts = to_epoch(m.group(1))
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        turns.append((t_ts, body))
    parsed = {'created_ts': created_ts, 'role': role, 'turns': turns}
    with _DOUBAO_SIDECAR_LOCK:
        if len(_DOUBAO_ASSIGN_CACHE) > 256:
            _DOUBAO_ASSIGN_CACHE.clear()
        _DOUBAO_ASSIGN_CACHE[key] = (sig, parsed)
    return parsed


def _read_tail_text(path, max_bytes):
    try:
        st = path.stat()
        with path.open('rb') as fh:
            if st.st_size > max_bytes:
                fh.seek(st.st_size - max_bytes)
                raw = fh.read()
                nl = raw.find(b'\n')
                if nl >= 0:
                    raw = raw[nl + 1:]
            else:
                raw = fh.read()
        return raw.decode('utf-8', 'replace')
    except OSError:
        return ''


def _doubao_read_infra_timings(user_data_dir, conversation_id):
    """Read real tool start/end timestamps & ok status from Doubao agent_infra_*.log."""
    if not user_data_dir or not conversation_id:
        return {}
    log_dir = Path(user_data_dir) / 'sdk_storage' / 'log' / 'agent_infra'
    if not log_dir.is_dir():
        return {}
    try:
        files = sorted(
            (p for p in log_dir.glob('agent_infra_*.log') if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:2]
    except OSError:
        return {}
    merged = {}
    conv_needle = str(conversation_id).lower()
    for log_path in reversed(files):
        try:
            st = log_path.stat()
        except OSError:
            continue
        key = str(log_path)
        sig = (st.st_mtime, st.st_size)
        with _DOUBAO_SIDECAR_LOCK:
            cached = _DOUBAO_INFRA_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            by_conv = cached[1]
        else:
            text = _read_tail_text(log_path, 2 * 1024 * 1024)
            by_conv = {}
            by_task = {}
            for line in text.splitlines():
                if 'agent_infra invoke' not in line:
                    continue
                if 'agent_infra invoke result,' in line:
                    mr = _DOUBAO_INFRA_RESULT_RE.match(line)
                    if not mr:
                        continue
                    end_ts = to_epoch(mr.group(1))
                    tid = mr.group(2)
                    ok = mr.group(3) == 'true'
                    owner = by_task.get(tid)
                    if owner:
                        cid, tcid = owner
                        rec = by_conv.setdefault(cid, {}).setdefault(tcid, {})
                        if end_ts:
                            rec['end_ts'] = end_ts
                        rec['ok'] = ok
                else:
                    mi = _DOUBAO_INFRA_INVOKE_RE.match(line)
                    if not mi:
                        continue
                    start_ts = to_epoch(mi.group(1))
                    method = mi.group(2)
                    try:
                        sdk = json.loads(mi.group(3))
                    except ValueError:
                        continue
                    cid = str(sdk.get('conversation_id') or '').lower()
                    tcid = str(sdk.get('tcid') or '')
                    tid = mi.group(4)
                    if cid and tcid:
                        by_task[tid] = (cid, tcid)
                        by_conv.setdefault(cid, {})[tcid] = {
                            'start_ts': start_ts,
                            'end_ts': None,
                            'ok': None,
                            'method': method,
                        }
            with _DOUBAO_SIDECAR_LOCK:
                if len(_DOUBAO_INFRA_CACHE) > 32:
                    _DOUBAO_INFRA_CACHE.clear()
                _DOUBAO_INFRA_CACHE[key] = (sig, by_conv)
        hit = by_conv.get(conv_needle)
        if hit:
            merged.update(hit)
    return merged


def _doubao_parse_chromium_ts(line, ref_year, ref_month):
    m = _DOUBAO_CHROMIUM_TS_RE.match(line)
    if not m:
        return None
    mm, dd, hh, mi, ss, ms = (int(g) for g in m.groups())
    year = ref_year - 1 if (mm == 12 and ref_month == 1) else ref_year
    try:
        return datetime(year, mm, dd, hh, mi, ss, ms * 1000).timestamp()
    except ValueError:
        return None


def _doubao_read_frontend_lifecycle(user_data_dir, conversation_id):
    """Read turn start/end/error/cancel markers from Doubao saman_frontend_*.log."""
    if not user_data_dir or not conversation_id:
        return {}
    log_dir = Path(user_data_dir) / 'sdk_storage' / 'log'
    if not log_dir.is_dir():
        return {}
    try:
        files = sorted(
            (p for p in log_dir.glob('saman_frontend_*.log') if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:1]
    except OSError:
        return {}
    if not files:
        return {}
    log_path = files[0]
    try:
        st = log_path.stat()
    except OSError:
        return {}
    key = str(log_path)
    sig = (st.st_mtime, st.st_size)
    with _DOUBAO_SIDECAR_LOCK:
        cached = _DOUBAO_FRONTEND_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        by_conv = cached[1]
    else:
        dt_ref = datetime.fromtimestamp(st.st_mtime)
        m_yr = re.search(r'saman_frontend_(\d{4})\.', log_path.name)
        ref_year = int(m_yr.group(1)) if m_yr else dt_ref.year
        ref_month = dt_ref.month
        text = _read_tail_text(log_path, 4 * 1024 * 1024)
        by_conv = {}
        decoder = json.JSONDecoder()
        for line in text.splitlines():
            if ('on_message_session_end' not in line
                    and 'on_message_sending_start' not in line
                    and 'on_message_receiving_start' not in line
                    and 'on_batch_message_receiving_start' not in line):
                continue
            ts = _doubao_parse_chromium_ts(line, ref_year, ref_month)
            if ts is None:
                continue
            marker = 'logifier-report]: '
            pos = line.find(marker)
            if pos < 0:
                continue
            start_json = line.find('{', pos + len(marker))
            if start_json < 0:
                continue
            try:
                payload, _ = decoder.raw_decode(line, start_json)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            ev_name = str(payload.get('eventName') or payload.get('message') or '')
            meta = payload.get('meta') if isinstance(payload.get('meta'), dict) else {}
            cid = str(meta.get('conversation_id') or '').lower()
            if not cid:
                continue
            rec = by_conv.setdefault(cid, {
                'active_start_ts': None,
                'session_end_ts': None,
                'end_msg_id': '',
                'end_error': '',
                'end_cancelled': '',
            })
            if ev_name in ('on_message_sending_start', 'on_message_receiving_start', 'on_batch_message_receiving_start'):
                if rec['active_start_ts'] is None or ts > rec['active_start_ts']:
                    rec['active_start_ts'] = ts
            elif ev_name == 'on_message_session_end':
                prev_end = rec['session_end_ts']
                if prev_end is None or ts >= prev_end:
                    same_burst = (prev_end is not None and (ts - prev_end) <= 3.0)
                    rec['session_end_ts'] = ts
                    msg_id = str(meta.get('receive_message_id') or meta.get('message_id') or '').strip()
                    if msg_id:
                        rec['end_msg_id'] = msg_id
                    agent_err = str(meta.get('agent_error') or '').strip()
                    recv_err = str(meta.get('receive_err') or '').strip()
                    cancel_src = str(meta.get('cancel_source') or '').strip()
                    err_parts = []
                    if agent_err and agent_err.lower() not in ('0', 'false', 'none', 'null'):
                        err_parts.append(f'agent_error={agent_err}')
                    if recv_err and recv_err.lower() not in ('0', 'false', 'none', 'null'):
                        err_parts.append(recv_err)
                    new_err = '; '.join(err_parts)
                    new_cancel = cancel_src if cancel_src.lower() not in ('0', 'false', 'none', 'null') else ''
                    if new_err or not same_burst:
                        rec['end_error'] = new_err
                    if new_cancel or not same_burst:
                        rec['end_cancelled'] = new_cancel
        with _DOUBAO_SIDECAR_LOCK:
            if len(_DOUBAO_FRONTEND_CACHE) > 16:
                _DOUBAO_FRONTEND_CACHE.clear()
            _DOUBAO_FRONTEND_CACHE[key] = (sig, by_conv)
    return dict(by_conv.get(str(conversation_id).lower()) or {})


# ------------------------------------------------------------------- state model
class SessionState:
    """One session journal, normalized into a UI-ready snapshot."""

    def __init__(self, adapter, path, project='', session_id='', ctx_store=None):
        self.adapter = adapter
        self.path = Path(path)
        self.project = project
        self.session_id = (session_id or self.path.stem).lower()
        self._ctx_store = ctx_store
        self.cwd = ''
        self.title = ''
        self._model = ''
        self._explicit_context_window = False
        self._explicit_window_model = ''
        self.request_model = ''
        self.effort = ''
        self.context_window = None
        self.context_window_source = 'unknown'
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
        # Per-request observed context prompt tokens (ts, tokens, ratio_override).
        self.context_history = deque(maxlen=200)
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
        self._agy_gen_remaining = 0
        self._agy_first_completed_ts = None
        self._agy_saw_completed_at = False
        self._claude_req_starts = {}
        self._kimi_saw_usage_record = False
        self._kimi_last_usage_out = None
        self._last_model_for_window = ''
        self._model_peak_input = 0
        self._observed_compact_ceiling = None
        self._observed_error_window = None
        self._ratio_implied_samples = deque(maxlen=6)
        self._sawtooth_prev_input = 0
        self._sawtooth_climb_steps = 0
        self._compaction_count = 0
        self._last_compaction_at = None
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
        self.turn_status = ''
        self.turn_error = ''
        self.turn_error_code = ''
        self.turn_error_kind = ''
        self.turn_completed_ts = None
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
        self._doubao_conv_id = ''
        self._doubao_user_data_dir = None
        self._doubao_assign_turns = []
        self._doubao_assign_idx = 0
        self._doubao_infra_cache = {}
        self._doubao_last_end_key = None
        self._doubao_latest_real_ts = None
        if self.adapter.key == 'doubao':
            self._doubao_conv_id = self.session_id.split(':', 1)[0]
            self._doubao_user_data_dir = _doubao_find_user_data_dir(self.path)

    @property
    def model(self):
        return self._model

    @model.setter
    def model(self, value):
        cleaned = str(value or '').strip()
        prev = str(getattr(self, '_model', '') or '').strip()
        if cleaned and cleaned != '—' and prev and prev != '—' and prev.lower() != cleaned.lower():
            # Switching models mid-session must drop the previous model's explicit log
            # context window, derived ratio, and per-model observations before re-resolving.
            self._explicit_context_window = False
            self._explicit_window_model = ''
            self.context_window = None
            self.context_window_source = 'unknown'
            self.context_ratio = None
            self._model_peak_input = 0
            self._observed_compact_ceiling = None
            self._observed_error_window = None
            self._ratio_implied_samples.clear()
            self._sawtooth_prev_input = 0
            self._sawtooth_climb_steps = 0
            self._last_model_for_window = ''
        elif cleaned and cleaned != '—' and (not prev or prev == '—'):
            if getattr(self, '_explicit_context_window', False) and not getattr(self, '_explicit_window_model', ''):
                self._explicit_window_model = cleaned
        self._model = cleaned

    def _set_explicit_context_window(self, window, source='log'):
        val = _safe_int(window)
        if not val:
            return
        self.context_window = val
        self._explicit_context_window = True
        self._explicit_window_model = str(self._model or '').strip()
        self.context_window_source = source

    def _reset_turn_state(self):
        """Reset current-turn terminal state so a new turn never inherits a prior failure."""
        self.turn_status = 'running'
        self.turn_error = ''
        self.turn_error_code = ''
        self.turn_error_kind = ''
        self.turn_completed_ts = None
        self.last_error_ts = None
        self.last_error_text = ''

    @staticmethod
    def _classify_turn_error(raw_err, raw_status='', default_cancelled=False):
        """Extract and classify task_complete/turn errors (401/403/429/500/timeout/retries/cancel)."""
        code = ''
        msg = ''
        err_type = ''
        if isinstance(raw_err, dict):
            nested = raw_err.get('error') if isinstance(raw_err.get('error'), dict) else None
            msg = str(
                raw_err.get('message')
                or (nested.get('message') if nested else '')
                or raw_err.get('detail')
                or raw_err.get('reason')
                or ''
            ).strip()
            code = str(
                raw_err.get('status_code')
                or raw_err.get('http_status')
                or raw_err.get('status')
                or raw_err.get('code')
                or (nested.get('code') if nested else '')
                or ''
            ).strip()
            err_type = str(
                raw_err.get('type')
                or (nested.get('type') if nested else '')
                or ''
            ).strip()
        elif raw_err is not None:
            msg = str(raw_err).strip()
        if not msg and raw_status:
            msg = str(raw_status).strip()
        haystack = f'{code} {err_type} {msg} {raw_status}'.lower()

        http_match = re.search(r'(?:status\s*code|http|error|status)?\s*\b(401|403|429|500|502|503|504)\b', haystack)
        http_code = http_match.group(1) if http_match else (code if code in ('401', '403', '429', '500', '502', '503', '504') else '')

        if http_code == '401' or 'unauthorized' in haystack or 'invalid api key' in haystack or 'authentication' in haystack:
            return 'failed', '401', 'auth_error', msg or 'HTTP 401 鉴权失败'
        if http_code == '403' or 'forbidden' in haystack or 'permission denied' in haystack or 'access denied' in haystack:
            return 'failed', '403', 'forbidden', msg or 'HTTP 403 权限不足'
        if http_code == '429' or 'rate limit' in haystack or 'rate_limit' in haystack or 'too many requests' in haystack or 'quota' in haystack:
            return 'failed', '429', 'rate_limit', msg or 'HTTP 429 请求限流'
        if http_code in ('500', '502', '503', '504') or 'internal server error' in haystack or 'bad gateway' in haystack or 'service unavailable' in haystack:
            return 'failed', (http_code or '500'), 'server_error', msg or f'HTTP {http_code or 500} 服务端错误'
        if 'timeout' in haystack or 'timed out' in haystack or 'deadline exceeded' in haystack or raw_status == 'timeout':
            return 'timeout', 'timeout', 'timeout', msg or '请求超时'
        if 'retry' in haystack or 'retries exhausted' in haystack or 'max retries' in haystack or 'exceeded retry' in haystack:
            return 'failed', 'retries_exhausted', 'retries_exhausted', msg or '重试耗尽'
        if default_cancelled or any(k in haystack for k in ('cancel', 'aborted', 'interrupted', 'sigint', 'user_abort')):
            return 'cancelled', 'cancelled', 'cancelled', msg or '任务已取消'
        return 'failed', (code or 'error'), (err_type or 'task_error'), msg or '任务执行失败'

    def _record_turn_failure(self, raw_err, ts, raw_status='', default_cancelled=False):
        t_status, err_code, err_kind, err_msg = self._classify_turn_error(
            raw_err, raw_status=raw_status, default_cancelled=default_cancelled
        )
        self.turn_status = t_status
        self.turn_error = preview(err_msg, 240)
        self.turn_error_code = err_code
        self.turn_error_kind = err_kind
        self.turn_completed_ts = ts
        self.last_error_ts = ts
        self.last_error_text = self.turn_error
        if t_status != 'cancelled':
            self.api_errors += 1
            self.errors += 1
        err_limit = CWS.extract_error_context_limit(raw_err)
        if err_limit:
            self._observed_error_window = err_limit
            if self._ctx_store is not None and self.model:
                self._ctx_store.record_error_limit(self.adapter.key, self.model, err_limit, observed_at=ts)
        prefix = f'[{err_code}] ' if err_code and err_code not in ('error', 'cancelled', 'timeout') and err_code not in self.turn_error else ''
        self._event('error', ts, text=preview(f'{prefix}{self.turn_error}', 240))

    def _record_compaction(self, pre_tokens, ts, *, emit_event=True):
        pre_cp = max(0, int(pre_tokens or 0))
        if pre_cp >= CWS.MIN_COMPACTION_OBSERVATION:
            self._observed_compact_ceiling = max(self._observed_compact_ceiling or 0, pre_cp)
            self._model_peak_input = max(self._model_peak_input, pre_cp)
            if not self.context_history or self.context_history[-1][1] != pre_cp:
                self.context_history.append((float(ts), int(pre_cp), None))
            if self._ctx_store is not None and self.model:
                self._ctx_store.record_compaction(self.adapter.key, self.model, pre_cp, observed_at=ts)
        self._compaction_count += 1
        self._last_compaction_at = ts
        if emit_event:
            note = f'上下文自动压缩（压缩前 {pre_cp:,} token）' if pre_cp else '上下文压缩'
            self._event('compact', ts, text=note)

    # -------------------------------------------------------------- ingestion
    def reset(self):
        self.__init__(self.adapter, self.path, self.project, self.session_id, ctx_store=self._ctx_store)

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
        if self.adapter.key == 'doubao':
            self._doubao_prepare_sidecar()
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
            if self.adapter.key == 'doubao':
                self._sync_doubao_sidecar()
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
        if self.adapter.key == 'doubao':
            self._sync_doubao_sidecar()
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
        elif akey in ('pi', 'step'):
            self._consume_pi(kind, event, ts)
        elif akey == 'codex':
            self._consume_codex(kind, event, ts)
        elif akey == 'trae-cn' and kind in ('session_meta', 'turn_context', 'event_msg', 'response_item', 'token_usage_record', 'world_state'):
            self._consume_codex(kind, event, ts)
        elif akey == 'claude':
            self._consume_claude(kind, event, ts)
        elif akey == 'antigravity':
            self._consume_antigravity(kind, event, ts)
        elif akey == 'zcode':
            self._consume_zcode(kind, event, ts)
        elif akey in ('dsh', 'dsh-tauri', 'dsh-tui'):
            self._consume_dsh(kind, event, ts)
        elif akey == 'kimi':
            self._consume_kimi(kind, event, ts)
        elif akey == 'minimax':
            self._consume_minimax(kind, event, ts)
        elif akey == 'doubao':
            self._consume_doubao(kind, event, ts)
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
        if akey in ('dsh', 'dsh-tauri', 'dsh-tui'):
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
        if self.adapter.key in ('pi', 'step', 'codex', 'claude', 'antigravity', 'zcode', 'dsh', 'dsh-tauri', 'dsh-tui', 'kimi', 'minimax', 'opencode', 'trae-cn', 'ollama') or self.adapter.key not in _BUILTIN_ADAPTER_KEYS:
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
                self._set_explicit_context_window(window, 'log')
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
                self._reset_turn_state()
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
        if kind == 'system' and event.get('subtype') in ('compact_boundary', 'compact', 'microcompact_boundary'):
            self.generating = False
            meta = event.get('compactMetadata') or event.get('compact_metadata') or {}
            pre_tok = _safe_int(
                (meta.get('preTokens') if isinstance(meta, dict) else None)
                or (meta.get('pre_tokens') if isinstance(meta, dict) else None)
                or event.get('preTokens')
                or event.get('pre_tokens')
            ) or self.last_input_tokens
            self._record_compaction(pre_tok, ts)
            return
        if kind == 'system' and event.get('subtype') in ('error', 'api_error'):
            self.generating = False
            raw_err = event.get('error') if event.get('error') is not None else event.get('message')
            self._record_turn_failure(raw_err, ts, raw_status='failed')

    # ----------------------------------------------------------- WorkBuddy
    @staticmethod
    def _workbuddy_gen_seconds(usage):
        """Extract exact LLM call duration (seconds) from WorkBuddy 5.x rawUsage.model_calls."""
        if not isinstance(usage, dict):
            return None
        calls = usage.get('model_calls')
        if not isinstance(calls, list) or not calls:
            return None
        chosen = None
        for call in reversed(calls):
            if isinstance(call, dict) and str(call.get('result') or '').lower() == 'success':
                chosen = call
                break
        if chosen is None:
            chosen = calls[-1] if isinstance(calls[-1], dict) else None
        if not chosen:
            return None
        dur_ms = chosen.get('duration_ms')
        if isinstance(dur_ms, (int, float)) and 50 <= float(dur_ms) <= MAX_GENERATION_SECONDS * 1000.0:
            return float(dur_ms) / 1000.0
        return None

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
                self._set_explicit_context_window(win, 'log')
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
                    self._reset_turn_state()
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
                    self.cache_observed |= (
                        (usage.get('prompt_tokens_details') or {}).get('cached_tokens') is not None
                        or usage.get('prompt_cache_hit_tokens') is not None
                    )
                    cached = _safe_int((usage.get('prompt_tokens_details') or {}).get('cached_tokens'))
                    cached = cached or _safe_int(usage.get('prompt_cache_hit_tokens'))
                    self._add_usage(
                        provider.get('messageId') or provider.get('conversationRequestId'),
                        _safe_int(usage.get('prompt_tokens') or usage.get('input_tokens')
                                  or usage.get('inputTokens')),
                        _safe_int(usage.get('completion_tokens') or usage.get('output_tokens')
                                  or usage.get('outputTokens')),
                        cached, usage.get('credit'), ts,
                        generation_override=self._workbuddy_gen_seconds(usage))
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
                    cached, raw_usage.get('credit'), ts,
                    generation_override=self._workbuddy_gen_seconds(raw_usage))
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
            self.generating = False
            raw_err = event.get('error') if event.get('error') is not None else event.get('message')
            self._record_turn_failure(raw_err, ts, raw_status='failed')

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
        explicit_ctx = _extract_dict_context_window(event) or _extract_dict_context_window(data)
        if explicit_ctx:
            self._set_explicit_context_window(explicit_ctx, 'log')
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

        if role == 'user' or kind_low in ('user', 'prompt', 'user_message', 'user.message'):
            text = _extract_text((msg or event).get('content') or data.get('content') or event.get('text') or event.get('prompt'))
            if text.strip():
                self._reset_turn_state()
                self.prompts += 1
                self.turns += 1
                self._event('prompt', ts, text=preview(text, 200))
                if not self.title:
                    self.title = prompt_title(text)
                self._mark_generating(ts)
            return

        if kind_low in ('assistant.turn_start',):
            self._mark_generating(ts)
            return

        if kind_low in ('assistant.turn_end', 'session.shutdown'):
            self.generating = False
            return

        if kind_low == 'session.usage_record':
            u = data.get('usage') if isinstance(data.get('usage'), dict) else {}
            if u.get('responseModel'):
                self.model = str(u['responseModel'])
            if u.get('model'):
                self._set_request_model(u['model'])
            # Let the generic usage block below account for tokens once.

        if kind_low in ('tool_use', 'tool_call', 'function_call', 'tool_execution_start', 'tool.execution_start'):
            name = event.get('name') or event.get('tool') or data.get('toolName') or data.get('name') or 'tool'
            ident = (data.get('toolCallId') or event.get('toolCallId') or event.get('tool_call_id')
                     or event.get('id') or event.get('call_id')
                     or event.get('callId') or f'gen-{self._seq}')
            args = event.get('input') or event.get('arguments') or event.get('args') or data.get('arguments') or data.get('input')
            self._start_tool(ident, name, tool_detail(args), ts)
            return

        if kind_low in ('tool_result', 'function_call_result', 'tool_execution_end', 'tool.execution_complete'):
            ident = (data.get('toolCallId') or event.get('toolCallId') or event.get('tool_call_id')
                     or event.get('tool_use_id') or event.get('call_id')
                     or event.get('callId') or event.get('id'))
            raw_res = data.get('result') if data.get('result') is not None else event.get('result')
            res_dict = raw_res if isinstance(raw_res, dict) else {}
            shell_exec = data.get('shellExecution') if isinstance(data.get('shellExecution'), dict) else {}
            exit_code = shell_exec.get('exitCode')
            failed = bool(
                event.get('is_error') or event.get('isError')
                or data.get('success') is False
                or (isinstance(exit_code, int) and exit_code != 0)
                or res_dict.get('isError') or res_dict.get('is_error')
                or str(event.get('status') or '').lower() in ('error', 'failed'))
            out = (res_dict.get('output') if res_dict and 'output' in res_dict
                   else (res_dict.get('content') if res_dict and 'content' in res_dict
                         else (event.get('output') or event.get('content') or raw_res)))
            self._end_tool(ident, ts, 'error' if failed else 'success', text_chars(out),
                           error_text=preview(out, 200) if failed else '')
            return

        if role in ('tool', 'toolresult'):
            ident = (event.get('tool_call_id') or event.get('toolCallId')
                     or event.get('tool_use_id') or (msg or {}).get('tool_call_id')
                     or (msg or {}).get('toolCallId') or event.get('id'))
            out = (msg or event).get('content')
            if out is None:
                out = (msg or event).get('output')
            out_str = out if isinstance(out, str) else ''
            exit_m = re.match(r"^\s*Command\s+.*?\s+exited with code\s+(-?\d+)\.", out_str, re.DOTALL)
            failed = bool(
                event.get('is_error') or event.get('isError')
                or (msg or {}).get('is_error') or (msg or {}).get('isError')
                or (exit_m and int(exit_m.group(1)) != 0)
            )
            self._end_tool(ident, ts, 'error' if failed else 'success', text_chars(out),
                           error_text=preview(out, 200) if failed else '')
            self._mark_generating(ts)
            return

        if kind_low in ('error', 'api_error') or event.get('is_error'):
            self.generating = False
            raw_err = event.get('error') if event.get('error') is not None else (event.get('message') or '异常')
            self._record_turn_failure(raw_err, ts, raw_status=str(event.get('status') or 'failed'))
            return

        usage = event.get('usage') or (msg or {}).get('usage') or data.get('usage')
        if isinstance(usage, dict) and usage:
            in_tok = _safe_int(usage.get('input_tokens') or usage.get('prompt_tokens') or usage.get('inputTokens'))
            out_tok = _safe_int(usage.get('output_tokens') or usage.get('completion_tokens') or usage.get('outputTokens'))
            pt_details = usage.get('prompt_tokens_details') if isinstance(usage.get('prompt_tokens_details'), dict) else {}
            raw_cached = (
                usage.get('cache_read_input_tokens')
                if usage.get('cache_read_input_tokens') is not None
                else (
                    usage.get('cached_tokens')
                    if usage.get('cached_tokens') is not None
                    else (
                        usage.get('cacheReadTokens')
                        if usage.get('cacheReadTokens') is not None
                        else pt_details.get('cached_tokens')
                    )
                )
            )
            if raw_cached is not None:
                self.cache_observed = True
            cached = _safe_int(raw_cached)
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

    # ------------------------------------------------------------ Doubao Work
    def _doubao_prepare_sidecar(self):
        """Refresh sidecar assignment.md and agent_infra timings before reading new trajectory lines."""
        assign = _doubao_parse_assignment(self.path)
        self._doubao_assign_turns = assign.get('turns') or []
        created_ts = assign.get('created_ts')
        if created_ts and (self.first_ts is None or created_ts < self.first_ts):
            self.first_ts = created_ts
        if self._doubao_user_data_dir and self._doubao_conv_id:
            self._doubao_infra_cache = _doubao_read_infra_timings(
                self._doubao_user_data_dir, self._doubao_conv_id)

    def _consume_doubao(self, kind, event, ts):
        """Parse Doubao Work (agent_mode) OpenAI-Chat trajectory.jsonl lines."""
        self.live_params.setdefault('protocol', 'Doubao Work')
        self.live_params.setdefault('provider', 'ByteDance Doubao')
        role = str(event.get('role') or '').lower()
        content = event.get('content')
        text = content if isinstance(content, str) else ''

        if role == 'user':
            self._reset_turn_state()
            self.prompts += 1
            self.turns += 1
            prompt_ts = ts
            matched_real_ts = None
            clean_text = text.strip()
            # Match prompt against assignment.md turns for accurate UTC timestamp
            for idx in range(self._doubao_assign_idx, len(self._doubao_assign_turns)):
                turn_ts, turn_body = self._doubao_assign_turns[idx]
                if clean_text and (turn_body.strip() == clean_text or clean_text in turn_body or turn_body in clean_text):
                    if turn_ts:
                        prompt_ts = turn_ts
                        matched_real_ts = turn_ts
                    self._doubao_assign_idx = idx + 1
                    break
            if matched_real_ts:
                self._doubao_latest_real_ts = max(self._doubao_latest_real_ts or matched_real_ts, matched_real_ts)
            if prompt_ts:
                if self.first_ts is None or prompt_ts < self.first_ts:
                    self.first_ts = prompt_ts
                self.last_ts = max(self.last_ts or prompt_ts, prompt_ts)
            if clean_text:
                if not self.title:
                    self.title = prompt_title(clean_text)
                self._event('prompt', prompt_ts, text=preview(clean_text, 200))
            self._mark_generating(prompt_ts)
            return

        if role == 'assistant':
            self.generating = False
            tool_calls = event.get('tool_calls') or ()
            if text.strip():
                self._event('response', ts, text=preview(text, 200))
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get('function') if isinstance(tc.get('function'), dict) else tc
                name = str(fn.get('name') or 'tool')
                ident = str(tc.get('id') or f'doubao:{self._seq}')
                args = fn.get('arguments') if fn.get('arguments') is not None else fn.get('args')
                if isinstance(args, str):
                    try:
                        parsed_args = json.loads(args)
                    except ValueError:
                        parsed_args = args
                else:
                    parsed_args = args
                if isinstance(parsed_args, dict) and parsed_args.get('description'):
                    detail = preview(parsed_args['description'], 180)
                else:
                    detail = tool_detail(parsed_args)
                infra = self._doubao_infra_cache.get(ident) or {}
                real_start = infra.get('start_ts')
                if real_start:
                    self._doubao_latest_real_ts = max(self._doubao_latest_real_ts or real_start, real_start)
                start_ts = real_start or ts
                if start_ts:
                    if self.first_ts is None or start_ts < self.first_ts:
                        self.first_ts = start_ts
                    self.last_ts = max(self.last_ts or start_ts, start_ts)
                self._start_tool(ident, name, detail, start_ts,
                                 fingerprint=_tool_fingerprint(parsed_args, detail))
            return

        if role in ('tool', 'toolresult'):
            ident = str(event.get('tool_call_id') or event.get('toolCallId') or event.get('id') or '')
            infra = self._doubao_infra_cache.get(ident) or {}
            real_end = infra.get('end_ts')
            if real_end:
                self._doubao_latest_real_ts = max(self._doubao_latest_real_ts or real_end, real_end)
            end_ts = real_end or ts
            if end_ts:
                self.last_ts = max(self.last_ts or end_ts, end_ts)
            exit_m = re.match(r"^\s*Command\s+.*?\s+exited with code\s+(-?\d+)\.", text, re.DOTALL)
            failed = bool(
                event.get('is_error') or event.get('isError')
                or (exit_m and int(exit_m.group(1)) != 0)
                or (infra.get('ok') is False)
            )
            self._end_tool(ident, end_ts, 'error' if failed else 'success', text_chars(content),
                           error_text=preview(text, 200) if failed else '')
            self._mark_generating(end_ts)
            return

    def _sync_doubao_sidecar(self):
        """Reconcile Doubao Work tool timings and frontend session lifecycle without duplicating events."""
        assign = _doubao_parse_assignment(self.path)
        created_ts = assign.get('created_ts')
        if created_ts and (self.first_ts is None or created_ts < self.first_ts):
            self.first_ts = created_ts
        turns = assign.get('turns') or []
        for t_ts, _ in turns:
            if t_ts:
                self._doubao_latest_real_ts = max(self._doubao_latest_real_ts or t_ts, t_ts)
        if not self.title and turns:
            # Prefer latest non-trivial user demand when trajectory has not flushed user line yet
            for _, body in reversed(turns):
                if body.strip():
                    self.title = prompt_title(body)
                    break
        if self.prompts == 0 and turns:
            self.prompts = len(turns)
            self.turns = max(self.turns, len(turns))
            last_turn_ts = turns[-1][0]
            if last_turn_ts:
                self.last_ts = max(self.last_ts or last_turn_ts, last_turn_ts)

        if not (self._doubao_user_data_dir and self._doubao_conv_id):
            return

        infra_map = self._doubao_infra_cache or _doubao_read_infra_timings(
            self._doubao_user_data_dir, self._doubao_conv_id)
        latest_inflight_ts = None
        for call in self.tools:
            info = infra_map.get(call.get('id'))
            if not info:
                continue
            if info.get('start_ts'):
                call['start'] = info['start_ts']
                self._doubao_latest_real_ts = max(self._doubao_latest_real_ts or info['start_ts'], info['start_ts'])
                if self.first_ts is None or info['start_ts'] < self.first_ts:
                    self.first_ts = info['start_ts']
            if info.get('end_ts') and call.get('end') is not None:
                call['end'] = info['end_ts']
                self._doubao_latest_real_ts = max(self._doubao_latest_real_ts or info['end_ts'], info['end_ts'])
        for info in infra_map.values():
            if info.get('start_ts') and not info.get('end_ts'):
                if latest_inflight_ts is None or info['start_ts'] > latest_inflight_ts:
                    latest_inflight_ts = info['start_ts']

        lc = _doubao_read_frontend_lifecycle(self._doubao_user_data_dir, self._doubao_conv_id)
        active_start_ts = lc.get('active_start_ts')
        session_end_ts = lc.get('session_end_ts')
        ref_real_ts = self._doubao_latest_real_ts
        if active_start_ts and (session_end_ts is None or active_start_ts > session_end_ts):
            if self.turn_status in ('completed', 'failed', 'timeout', 'cancelled'):
                self._reset_turn_state()
            self._doubao_latest_real_ts = max(self._doubao_latest_real_ts or active_start_ts, active_start_ts)
            self.last_ts = self._doubao_latest_real_ts
            if not self._pending:
                self._mark_generating(latest_inflight_ts or active_start_ts)
        elif session_end_ts and (ref_real_ts is None or session_end_ts >= ref_real_ts - 2.0):
            self.generating = False
            self._doubao_latest_real_ts = max(self._doubao_latest_real_ts or session_end_ts, session_end_ts)
            self.last_ts = self._doubao_latest_real_ts
            is_new_end = False
            end_key = lc.get('end_msg_id') or int(round(session_end_ts))
            if self._doubao_last_end_key != end_key:
                is_new_end = True
                self._doubao_last_end_key = end_key
            end_error = lc.get('end_error') or ''
            end_cancelled = lc.get('end_cancelled') or ''
            if end_error:
                if is_new_end:
                    self._record_turn_failure(end_error, session_end_ts, raw_status='failed')
            elif end_cancelled:
                if is_new_end:
                    self._record_turn_failure(
                        f'任务已取消 ({end_cancelled})',
                        session_end_ts,
                        raw_status='cancelled',
                        default_cancelled=True,
                    )
            elif self.turn_status not in ('failed', 'timeout', 'cancelled'):
                self.turn_status = 'completed'
                self.turn_completed_ts = session_end_ts
        elif latest_inflight_ts and (ref_real_ts is None or latest_inflight_ts >= ref_real_ts):
            self._doubao_latest_real_ts = latest_inflight_ts
            self.last_ts = latest_inflight_ts
            if not self._pending:
                self._mark_generating(latest_inflight_ts)
        elif self._doubao_latest_real_ts is not None:
            self.last_ts = self._doubao_latest_real_ts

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
        if kind == 'custom' and event.get('customType') == 'step.usage_provenance':
            data = event.get('data') if isinstance(event.get('data'), dict) else {}
            win = _safe_int(data.get('contextWindow'))
            if win:
                self._set_explicit_context_window(win, 'log')
            if data.get('requestedProvider'):
                self.live_params['provider'] = str(data['requestedProvider'])
            if data.get('api'):
                self.live_params['protocol'] = str(data['api'])
            dur_ms = data.get('durationMs')
            if isinstance(dur_ms, (int, float)) and dur_ms >= 50 and self.generation_history:
                last_gen = self.generation_history[-1]
                if abs(last_gen['at'] - ts) < 5.0:
                    last_gen['seconds'] = float(dur_ms) / 1000.0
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
                self._reset_turn_state()
                self.prompts += 1
                self.turns += 1
                self._event('prompt', ts, text=preview(text, 200))
                if not self.title:
                    self.title = prompt_title(text)
                self._mark_generating(ts)
            return
        if role == 'assistant':
            if message.get('model'):
                self.model = str(message.get('model'))
            if message.get('thinkingLevel'):
                self.effort = str(message.get('thinkingLevel'))
            if self.context_window is None and not self._window_checked:
                self._window_checked = True
                cfg_win = pi_model_window(self.adapter.data_root, self.model)
                if cfg_win:
                    self.context_window = cfg_win
                    self.context_window_source = 'config'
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
            stop_reason = str(message.get('stopReason') or '').strip().lower()
            if stop_reason == 'error':
                self.generating = False
                raw_err = message.get('errorMessage') or message.get('error') or '模型请求失败'
                self._record_turn_failure(raw_err, ts, raw_status='failed')
            elif stop_reason in ('aborted', 'cancelled', 'canceled'):
                self.generating = False
                for ident in list(self._pending.keys()):
                    self._end_tool(ident, ts, 'error', 0, error_text='轮次中断')
                self._record_turn_failure(message.get('errorMessage') or '轮次中断', ts, raw_status='cancelled', default_cancelled=True)
            elif stop_reason in ('stop', 'end_turn', 'length') and not self._pending:
                self.generating = False
                self.turn_status = 'completed'
                self.turn_error = ''
                self.turn_error_code = ''
                self.turn_error_kind = ''
                self.turn_completed_ts = ts
            return
        if role == 'toolResult':
            details = message.get('details') if isinstance(message.get('details'), dict) else {}
            exec_info = details.get('execution') if isinstance(details.get('execution'), dict) else {}
            exit_code = exec_info.get('exitCode')
            failed = (message.get('isError') is True) or (isinstance(exit_code, int) and exit_code != 0)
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
            if ptype in ('task_started', 'turn_started'):
                self._reset_turn_state()
                win = _safe_int(payload.get('model_context_window'))
                if win:
                    self._set_explicit_context_window(win, 'log')
                self.turns += 1
                self.prompts += 1
                self._codex_req_start = ts
                self._mark_generating(ts)
            elif ptype == 'token_count':
                info = payload.get('info') if isinstance(payload.get('info'), dict) else {}
                win = _safe_int(info.get('model_context_window'))
                if win:
                    self._set_explicit_context_window(win, 'log')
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
                else:
                    # Trae CLI reports usage under info.per_model_token_usage.entries
                    pm = info.get('per_model_token_usage') if isinstance(info.get('per_model_token_usage'), dict) else {}
                    entries = pm.get('entries') if isinstance(pm.get('entries'), list) else []
                    for ent in entries:
                        if not isinstance(ent, dict):
                            continue
                        u = ent.get('usage') if isinstance(ent.get('usage'), dict) else {}
                        in_tok = _safe_int(u.get('inputTokens'))
                        out_tok = _safe_int(u.get('outputTokens'))
                        cached_tok = _safe_int(u.get('cachedInputTokens'))
                        self.cache_observed |= u.get('cachedInputTokens') is not None
                        ident = ent.get('identity') if isinstance(ent.get('identity'), dict) else {}
                        if ident.get('model'):
                            self.model = str(ident['model'])
                        if ident.get('modelProviderId'):
                            self.live_params['provider'] = str(ident['modelProviderId'])
                        if in_tok or out_tok:
                            gen_s = (ts - self._codex_req_start) if self._codex_req_start is not None else None
                            self._codex_req_start = None
                            self._add_usage(
                                f"trae:{event.get('ordinal') or self._seq}:{ident.get('model') or ''}",
                                in_tok, out_tok, cached_tok, None, ts,
                                generation_override=gen_s)
            elif ptype == 'user_message':
                msg = str(payload.get('message') or '').strip()
                self._reset_turn_state()
                if msg:
                    if not self.title:
                        self.title = prompt_title(msg)
                    self._codex_req_start = ts
                    self._event('prompt', ts, text=preview(msg, 200))
            elif ptype == 'task_complete':
                self.generating = False
                self._codex_req_start = None
                for ident in list(self._pending.keys()):
                    self._end_tool(ident, ts, 'error', 0, error_text='轮次结束未收到工具输出')
                raw_err = payload.get('error')
                raw_status = str(payload.get('status') or '').strip().lower()
                if raw_err or raw_status in ('error', 'failed', 'timeout', 'cancelled', 'canceled', 'aborted', 'interrupted'):
                    self._record_turn_failure(raw_err, ts, raw_status=raw_status)
                else:
                    self.turn_status = 'completed'
                    self.turn_error = ''
                    self.turn_error_code = ''
                    self.turn_error_kind = ''
                    self.turn_completed_ts = ts
                    msg = payload.get('last_agent_message')
                    if msg:
                        self._event('response', ts, text=preview(msg, 200))
            elif ptype in ('error', 'turn_error', 'stream_error', 'request_error', 'api_error'):
                self.generating = False
                self._codex_req_start = None
                raw_err = payload.get('error') if payload.get('error') is not None else payload.get('message') or payload
                self._record_turn_failure(raw_err, ts, raw_status=str(payload.get('status') or 'failed'))
            elif ptype in ('context_compacted', 'compacted'):
                pre_tok = _safe_int(
                    payload.get('pre_tokens') or payload.get('tokens_before') or payload.get('preTokens')
                ) or self.last_input_tokens
                self._record_compaction(pre_tok, ts)
            elif ptype == 'turn_aborted':
                self.generating = False
                self._codex_req_start = None
                for ident in list(self._pending.keys()):
                    self._end_tool(ident, ts, 'error', 0)
                reason = payload.get('error') or payload.get('reason') or 'interrupted'
                self._record_turn_failure(reason, ts, raw_status='cancelled', default_cancelled=True)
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
                        self._reset_turn_state()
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
                t_low = text.lower()
                failed = (
                    ('error' in t_low and ('exit code' in t_low or 'traceback' in t_low))
                    or bool(re.search(r'(?im)(?:^|[\[\s])exit\s+code[:\s]+(-?[1-9]\d*)', text))
                )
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
            if event.get('isApiErrorMessage') or msg.get('error') or event.get('error'):
                raw_err = event.get('error') or msg.get('error') or ''.join(
                    str(p.get('text') or '') for p in (msg.get('content') or []) if isinstance(p, dict)
                ).strip() or 'API 请求失败'
                self._record_turn_failure(raw_err, ts, raw_status='failed')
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
                self._reset_turn_state()
                self.prompts += 1
                self.turns += 1
                if not self.title:
                    self.title = prompt_title(text)
                self._event('prompt', ts, text=preview(text, 200))
                self._mark_generating(ts)
            return
        if kind == 'system' and event.get('subtype') in ('compact_boundary', 'compact', 'microcompact_boundary'):
            self.generating = False
            meta = event.get('compactMetadata') or event.get('compact_metadata') or {}
            pre_tok = _safe_int(
                (meta.get('preTokens') if isinstance(meta, dict) else None)
                or (meta.get('pre_tokens') if isinstance(meta, dict) else None)
                or event.get('preTokens')
                or event.get('pre_tokens')
            ) or self.last_input_tokens
            self._record_compaction(pre_tok, ts)
            return
        if kind == 'system' and event.get('subtype') in ('error', 'api_error'):
            self.generating = False
            raw_err = event.get('error') if event.get('error') is not None else event.get('message')
            self._record_turn_failure(raw_err, ts, raw_status='failed')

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
            self._reset_turn_state()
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
            raw_err = event.get('error') if event.get('error') is not None else (event.get('content') or '模型请求失败')
            self._record_turn_failure(raw_err, ts, raw_status='failed')
            return
        if kind == 'GENERIC':
            raw_status = str(event.get('status') or '').upper()
            completed_ts = self._agy_generic_completed_ts(event.get('content'))
            if completed_ts is not None:
                self._agy_saw_completed_at = True
            if self._agy_last_gen is not None:
                gen_start, gen_tok, had_entry = self._agy_last_gen
                is_first = self._agy_first_completed_ts is None
                if is_first:
                    if completed_ts is not None:
                        self._agy_first_completed_ts = completed_ts
                    should_update = completed_ts is not None
                else:
                    prev_s = (self.generation_history[-1]['seconds']
                              if (had_entry and self.generation_history) else None)
                    prev_tps = (gen_tok / prev_s) if (prev_s and prev_s > 0) else 0.0
                    # Only extend past the first tool call when subsequent calls overlap
                    # (parallel streaming) or when integer-second tying causes an absurd spike.
                    should_update = (
                        completed_ts is not None
                        and (ts < self._agy_first_completed_ts
                             or (ts == self._agy_first_completed_ts and prev_tps > 600.0))
                    )
                if should_update and gen_tok > 0:
                    gen_s = ts - gen_start
                    if 0.5 <= gen_s <= MAX_GENERATION_SECONDS:
                        row = {'at': float(ts), 'tokens': max(0, gen_tok), 'seconds': gen_s}
                        if had_entry and self.generation_history:
                            self.generation_history[-1] = row
                        else:
                            self.generation_history.append(row)
                            had_entry = True
                # Parallel tool calls in one PLANNER_RESPONSE emit one GENERIC per call;
                # keep updating until the last overlapping call in the batch starts so
                # streaming time of large parallel tool payloads is not truncated.
                self._agy_gen_remaining = max(0, self._agy_gen_remaining - 1)
                if self._agy_gen_remaining > 0 and (is_first or should_update):
                    self._agy_last_gen = (gen_start, gen_tok, had_entry)
                else:
                    self._agy_last_gen = None
                    self._agy_first_completed_ts = None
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
        if kind == 'CHECKPOINT':
            self.generating = False
            self._agy_last_gen = None
            in_tok = _safe_int(event.get('input_tokens'))
            out_tok = _safe_int(event.get('output_tokens'))
            self.cache_observed |= event.get('cache_read_tokens') is not None
            cache_tok = _safe_int(event.get('cache_read_tokens'))
            total_prompt = in_tok + cache_tok
            pre_cp = max(self.last_input_tokens, total_prompt)
            if total_prompt or out_tok:
                self._add_usage(f"agy:cp:{event.get('step_index') or self._seq}",
                                total_prompt, out_tok, cache_tok, None, ts,
                                generation_override=False, update_context=False)
            self._record_compaction(pre_cp, ts)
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
                self._record_turn_failure(event.get('error') or '模型请求失败', ts, raw_status='failed')
            elif self.turn_status in ('failed', 'timeout', 'cancelled'):
                self.turn_status = 'running'
                self.turn_error = ''
                self.turn_error_code = ''
                self.turn_error_kind = ''
                self.last_error_ts = None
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
                    self._agy_gen_remaining = len(event.get('tool_calls') or [])
                    self._agy_first_completed_ts = None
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
                win = _safe_int(cfg['contextWindow'])
                if win:
                    self._set_explicit_context_window(win, 'log')
            if cfg.get('reasoningEffort'):
                self.effort = str(cfg['reasoningEffort'])
            if cfg.get('temperature') is not None:
                self.live_params['temperature'] = cfg['temperature']
            if cfg.get('topP') is not None:
                self.live_params['top_p'] = cfg['topP']
            return
        if kind == 'user/message':
            src = data.get('source') if isinstance(data.get('source'), dict) else {}
            src_kind = str(src.get('kind') or '').lower()
            parts = data.get('content') if isinstance(data.get('content'), list) else []
            text = ''.join(p.get('text') or '' for p in parts if isinstance(p, dict) and p.get('type') == 'text').strip()
            is_injected = text.startswith('<system-reminder>')
            if src_kind == 'user' or (not src_kind and not is_injected):
                self._reset_turn_state()
                self.prompts += 1
                self.turns += 1
                if text:
                    if not self.title:
                        self.title = prompt_title(text)
                    self._event('prompt', ts, text=preview(text, 200))
                self._mark_generating(ts)
            return
        if kind in ('error', 'turn/error', 'step/error', 'api/error'):
            self.generating = False
            raw_err = data.get('error') if data.get('error') is not None else (data.get('message') or event.get('error') or '模型请求失败')
            self._record_turn_failure(raw_err, ts, raw_status=str(data.get('status') or 'failed'))
            return
        if kind in ('step/end', 'turn/end'):
            self.generating = False
            if kind == 'turn/end':
                for ident in list(self._pending.keys()):
                    self._end_tool(ident, ts, 'error', 0, error_text='轮次结束未收到工具输出')
                raw_err = data.get('error')
                raw_st = str(data.get('status') or data.get('reason') or '').strip().lower()
                if raw_err or raw_st in ('error', 'failed', 'timeout', 'cancelled', 'canceled', 'aborted'):
                    self._record_turn_failure(raw_err or raw_st, ts, raw_status=raw_st, default_cancelled=(raw_st in ('cancelled', 'canceled', 'aborted')))
                elif self.turn_status not in ('failed', 'timeout', 'cancelled'):
                    self.turn_status = 'completed'
                    self.turn_completed_ts = ts
            return
        if kind == 'assistant/message':
            self.generating = False
            usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
            if usage:
                self.cache_observed |= usage.get('cacheReadTokens') is not None
                in_tok = _safe_int(usage.get('inputTokens'))
                cache_read = _safe_int(usage.get('cacheReadTokens'))
                tot_tok = _safe_int(usage.get('totalTokens'))
                out_tok = _safe_int(usage.get('outputTokens'))
                # DSH stores non-cached inputTokens separately from cacheReadTokens
                # when totalTokens == inputTokens + cacheReadTokens + outputTokens.
                prompt_tok = (in_tok + cache_read) if (cache_read and tot_tok and in_tok + cache_read + out_tok == tot_tok) else in_tok
                self._add_usage(
                    f"dsh:{event.get('seq') or self._seq}",
                    prompt_tok,
                    out_tok,
                    cache_read,
                    None, ts)
            if data.get('error') or str(data.get('stopReason') or '').lower() == 'error':
                self._record_turn_failure(data.get('error') or data.get('errorMessage') or '模型请求失败', ts, raw_status='failed')
            return
        if kind == 'tool/call':
            self._start_tool(data.get('callId'), data.get('name') or 'tool',
                             tool_detail(data.get('arguments')), ts)
            return
        if kind == 'tool/result':
            msg = data.get('message') if isinstance(data.get('message'), dict) else {}
            src = msg.get('source') if isinstance(msg.get('source'), dict) else {}
            out_text = preview(msg.get('content'), 200)
            failed = bool(msg.get('isError')) or bool(
                re.search(r'(?im)(?:^|[\[\s])exit\s+code[:\s]+(-?[1-9]\d*)', out_text))
            self._end_tool(src.get('callId') or msg.get('toolCallId') or data.get('callId'), ts,
                           'error' if failed else 'success',
                           text_chars(msg.get('content')),
                           error_text=out_text if failed else '')
            self._mark_generating(ts)

    # --------------------------------------------------------------- Kimi Code
    def _consume_kimi(self, kind, event, ts):
        self.live_params.setdefault('protocol', 'Kimi Code CLI')
        if kind == 'profile.bind':
            if event.get('modelAlias'):
                self.model = str(event['modelAlias'])
                self._set_request_model(event['modelAlias'])
            if event.get('thinkingEffort'):
                self.effort = str(event['thinkingEffort'])
            return
        if kind == 'turn.prompt':
            self._reset_turn_state()
            self.prompts += 1
            self.turns += 1
            parts = event.get('input') if isinstance(event.get('input'), list) else []
            text = ''.join(p.get('text') or '' for p in parts if isinstance(p, dict) and p.get('type') == 'text')
            if text.strip():
                if not self.title:
                    self.title = prompt_title(text)
                self._event('prompt', ts, text=preview(text, 200))
            self._mark_generating(ts)
            return
        if kind == 'usage.record':
            self._kimi_saw_usage_record = True
            if event.get('model'):
                self.model = str(event['model'])
            usage = event.get('usage') if isinstance(event.get('usage'), dict) else {}
            if usage:
                in_other = _safe_int(usage.get('inputOther'))
                cache_read = _safe_int(usage.get('inputCacheRead'))
                cache_create = _safe_int(usage.get('inputCacheCreation'))
                out_tok = _safe_int(usage.get('output'))
                prompt_tok = in_other + cache_read + cache_create
                self.cache_observed |= usage.get('inputCacheRead') is not None
                if prompt_tok or out_tok:
                    if out_tok:
                        self._kimi_last_usage_out = (out_tok, float(ts))
                    self._add_usage(
                        f"kimi-usage:{event.get('time') or self._seq}",
                        prompt_tok, out_tok, cache_read, None, ts)
            return
        if kind == 'context.append_loop_event':
            ev = event.get('event') if isinstance(event.get('event'), dict) else {}
            etype = ev.get('type')
            if etype == 'step.begin':
                self._mark_generating(ts)
            elif etype == 'step.end':
                self.generating = False
                ttft_ms = ev.get('llmFirstTokenLatencyMs')
                stream_ms = ev.get('llmStreamDurationMs')
                gen_s = None
                if isinstance(ttft_ms, (int, float)) or isinstance(stream_ms, (int, float)):
                    total_ms = (float(ttft_ms) if isinstance(ttft_ms, (int, float)) else 0.0) + (
                        float(stream_ms) if isinstance(stream_ms, (int, float)) else 0.0)
                    if total_ms >= 50:
                        gen_s = total_ms / 1000.0
                # Enrich the latest usage.record entry with exact LLM duration
                if gen_s is not None and self.generation_history and abs(self.generation_history[-1]['at'] - ts) < 5.0:
                    self.generation_history[-1]['seconds'] = gen_s
                elif gen_s is not None and self._kimi_last_usage_out and abs(self._kimi_last_usage_out[1] - ts) < 5.0:
                    self.generation_history.append({
                        'at': float(ts),
                        'tokens': max(0, int(self._kimi_last_usage_out[0])),
                        'seconds': gen_s,
                    })
                    self._kimi_last_usage_out = None
                elif ev.get('usage'):
                    u = ev['usage']
                    in_other = _safe_int(u.get('inputOther'))
                    cache_read = _safe_int(u.get('inputCacheRead'))
                    cache_create = _safe_int(u.get('inputCacheCreation'))
                    out_tok = _safe_int(u.get('output'))
                    prompt_tok = in_other + cache_read + cache_create
                    self.cache_observed |= u.get('inputCacheRead') is not None
                    if not self._kimi_saw_usage_record and (prompt_tok or out_tok):
                        self._add_usage(
                            f"kimi-step:{ev.get('uuid') or self._seq}",
                            prompt_tok, out_tok, cache_read, None, ts,
                            generation_override=gen_s)
            elif etype == 'tool.call':
                self._start_tool(
                    ev.get('toolCallId') or ev.get('id') or ev.get('callId'),
                    ev.get('name') or 'tool',
                    tool_detail(ev.get('arguments') or ev.get('args')), ts)
            elif etype == 'tool.result':
                raw_res = ev.get('result')
                res_dict = raw_res if isinstance(raw_res, dict) else {}
                failed = bool(
                    ev.get('isError') or ev.get('is_error')
                    or res_dict.get('isError') or res_dict.get('is_error'))
                out = (res_dict.get('output') if res_dict and 'output' in res_dict
                       else (raw_res if raw_res is not None else ev.get('output')))
                self._end_tool(
                    ev.get('toolCallId') or ev.get('id') or ev.get('callId'), ts,
                    'error' if failed else 'success', text_chars(out),
                    error_text=preview(out, 200) if failed else '')
            return
        if kind == 'turn.ended':
            self.generating = False
            reason = str(event.get('reason') or '').lower()
            if reason in ('aborted', 'cancelled', 'canceled', 'failed', 'error'):
                for ident in list(self._pending.keys()):
                    self._end_tool(ident, ts, 'error', 0, error_text=f'轮次结束: {reason}')
                self._record_turn_failure(
                    event.get('error') or event.get('message') or reason,
                    ts,
                    raw_status=reason,
                    default_cancelled=(reason in ('aborted', 'cancelled', 'canceled')),
                )
            elif reason == 'completed':
                if self._pending:
                    for ident in list(self._pending.keys()):
                        self._end_tool(ident, ts, 'error', 0, error_text='轮次结束未收到工具输出')
                self.turn_status = 'completed'
                self.turn_completed_ts = ts
            rm = event.get('replyModel') if isinstance(event.get('replyModel'), dict) else {}
            if rm.get('model'):
                self.model = str(rm['model'])
            if rm.get('provider'):
                self.live_params['provider'] = str(rm['provider'])
            dur_ms = event.get('durationMs')
            if isinstance(dur_ms, (int, float)) and dur_ms >= 50 and self.generation_history:
                last_gen = self.generation_history[-1]
                if abs(last_gen['at'] - ts) < 5.0 and not last_gen.get('seconds'):
                    last_gen['seconds'] = float(dur_ms) / 1000.0
            return

    # ------------------------------------------------------------ MiniMax Code
    def _consume_minimax(self, kind, event, ts):
        self.live_params.setdefault('protocol', 'MiniMax Code CLI')
        msg = event.get('message') if isinstance(event.get('message'), dict) else event
        role = str(msg.get('role') or '').lower()
        msg_ts = to_epoch(msg.get('timestamp')) or ts
        if msg_ts:
            if self.first_ts is None:
                self.first_ts = msg_ts
            self.last_ts = max(self.last_ts or msg_ts, msg_ts)
        if msg.get('model'):
            self.model = str(msg['model'])
            self._set_request_model(msg['model'])
        if msg.get('provider'):
            self.live_params['provider'] = str(msg['provider'])
        parts = msg.get('content') if isinstance(msg.get('content'), list) else []
        if role == 'user':
            results = [p for p in parts if isinstance(p, dict) and p.get('type') == 'tool_result']
            if results:
                for p in results:
                    failed = bool(p.get('is_error') or p.get('isError'))
                    out = p.get('content') if p.get('content') is not None else p.get('output')
                    self._end_tool(
                        p.get('tool_use_id') or p.get('toolCallId') or p.get('tool_call_id') or p.get('id'),
                        msg_ts, 'error' if failed else 'success', text_chars(out),
                        error_text=preview(out, 200) if failed else '')
                self._mark_generating(msg_ts)
                return
            self._reset_turn_state()
            self.prompts += 1
            self.turns += 1
            text = ''.join(p.get('text') or '' for p in parts if isinstance(p, dict) and p.get('type') == 'text')
            if text.strip():
                if not self.title:
                    self.title = prompt_title(text)
                self._event('prompt', msg_ts, text=preview(text, 200))
            self._mark_generating(msg_ts)
            return
        if role == 'assistant':
            self.generating = False
            usage = msg.get('usage') if isinstance(msg.get('usage'), dict) else {}
            if usage:
                in_tok = _safe_int(usage.get('input'))
                cache_read = _safe_int(usage.get('cacheRead'))
                cache_write = _safe_int(usage.get('cacheWrite'))
                out_tok = _safe_int(usage.get('output'))
                prompt_tok = in_tok + cache_read + cache_write
                self.cache_observed |= usage.get('cacheRead') is not None
                cost = usage.get('cost')
                credit = cost.get('total') if isinstance(cost, dict) else cost
                ident = msg.get('responseId') or event.get('message_id') or f"mcode:{self._seq}"
                self._add_usage(ident, prompt_tok, out_tok, cache_read, credit, msg_ts)
            for p in parts:
                if isinstance(p, dict) and p.get('type') == 'text' and (p.get('text') or '').strip():
                    self._event('response', msg_ts, text=preview(p['text'], 200))
                elif isinstance(p, dict) and p.get('type') in ('toolCall', 'tool_use', 'tool_call'):
                    self._start_tool(p.get('id') or p.get('toolCallId'), p.get('name') or 'tool',
                                     tool_detail(p.get('arguments') or p.get('input')), msg_ts)
            return
        if role in ('toolresult', 'tool'):
            failed = bool(msg.get('isError') or msg.get('is_error'))
            out = msg.get('content') if msg.get('content') is not None else (msg.get('output') or parts)
            self._end_tool(
                msg.get('toolCallId') or msg.get('tool_call_id') or msg.get('tool_use_id') or msg.get('id'),
                msg_ts, 'error' if failed else 'success', text_chars(out),
                error_text=preview(out, 200) if failed else '')
            return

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
        if self.turn_status in ('failed', 'timeout', 'cancelled'):
            self.turn_status = 'running'
            self.turn_error = ''
            self.turn_error_code = ''
            self.turn_error_kind = ''
            self.last_error_ts = None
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
                   last_input_override=None, last_cached_override=None,
                   update_context=True):
        key = str(ident or f'usage:{self._seq}')
        if key in self._usage_keys:
            return
        self._usage_keys.add(key)
        if not (input_tokens or output_tokens or credit):
            return
        self.input_tokens += max(0, input_tokens)
        self.output_tokens += max(0, output_tokens)
        self.cached_tokens += max(0, cached)
        if update_context:
            eff_in = last_input_override if (last_input_override is not None and last_input_override > 0) else input_tokens
            eff_cached = last_cached_override if last_cached_override is not None else cached
            if eff_in:
                cur_in = max(0, int(eff_in))
                prev_in = self._sawtooth_prev_input
                if prev_in > 0:
                    if cur_in > prev_in:
                        self._sawtooth_climb_steps += 1
                    elif (self._sawtooth_climb_steps >= 2
                          and prev_in >= CWS.MIN_COMPACTION_OBSERVATION
                          and cur_in <= int(prev_in * 0.55)
                          and (prev_in - cur_in) >= 24_000):
                        self._record_compaction(prev_in, ts, emit_event=False)
                        self._sawtooth_climb_steps = 0
                self._sawtooth_prev_input = cur_in
                self.last_input_tokens = cur_in
                self._model_peak_input = max(self._model_peak_input, cur_in)
                if self._ctx_store is not None and self.model:
                    self._ctx_store.record_peak(self.adapter.key, self.model, cur_in, observed_at=ts)
                if ratio is not None and cur_in >= 2_000:
                    try:
                        r_val = float(ratio)
                        if 0.02 <= r_val <= 1.0:
                            implied = int(round(cur_in / r_val))
                            if CWS.MIN_VALID_WINDOW <= implied <= CWS.MAX_VALID_WINDOW:
                                self._ratio_implied_samples.append(implied)
                    except (TypeError, ValueError, ZeroDivisionError):
                        pass
                self.context_history.append((float(ts), cur_in, float(ratio) if ratio is not None else None))
            elif ratio is not None:
                try:
                    self.context_history.append((float(ts), None, float(ratio)))
                except (TypeError, ValueError):
                    pass
            if self.cache_observed and eff_in > 0:
                self.last_usage_input_tokens = max(0, int(eff_in))
                self.last_cached_tokens = max(0, min(int(eff_cached), self.last_usage_input_tokens))
        if credit:
            self.credits += float(credit)
            self.credits_seen = True
        if update_context and ratio is not None:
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
    def snapshot(self, now, running, process_running=True, *, allow_runtime=False, cmdline_window=None):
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
        process_status = 'running' if process_running else 'exited'
        if self.turn_status in ('failed', 'timeout', 'cancelled'):
            # Established terminal task error/cancel must NEVER be overwritten by process exit.
            status = self.turn_status
            task_status = self.turn_status
        elif not process_running:
            if self.turn_status == 'completed':
                status = 'completed'
                task_status = 'completed'
            else:
                status = 'offline'
                task_status = 'idle'
        elif not running:
            if self.turn_status == 'completed':
                status = 'completed'
                task_status = 'completed'
            else:
                status = 'ended'
                task_status = 'completed'
        elif pending:
            status = 'tool'
            task_status = 'running'
        elif self.last_error_ts and now - self.last_error_ts < 30:
            status = 'error'
            task_status = 'failed'
        elif is_generating:
            status = 'thinking'
            task_status = 'running'
        elif age is not None and age <= 8:
            status = 'thinking'
            task_status = 'running'
        elif age is not None and age <= 120:
            status = 'waiting'
            task_status = self.turn_status or 'running'
        else:
            status = 'idle'
            task_status = self.turn_status or 'idle'
        recent = [dict(call) for call in list(self.tools)[-12:]]
        for call in recent:
            call['duration'] = (max(0.0, call['end'] - call['start'])
                                if call.get('end') and call.get('start') else None)
        cur_peak = max(self._model_peak_input, self.last_input_tokens)
        if self._ctx_store is not None and self.model and cur_peak > 0:
            self._ctx_store.record_peak(self.adapter.key, self.model, cur_peak, observed_at=self.last_ts or now)
            if self._observed_compact_ceiling:
                self._ctx_store.record_compaction(self.adapter.key, self.model, self._observed_compact_ceiling, observed_at=self._last_compaction_at or now)
            if self._observed_error_window:
                self._ctx_store.record_error_limit(self.adapter.key, self.model, self._observed_error_window, observed_at=self.last_error_ts or now)
        if (self._explicit_context_window and self._explicit_window_model and self.model
                and self.model.lower() != self._explicit_window_model.lower()):
            self._explicit_context_window = False
            self._explicit_window_model = ''
            self.context_window = None
            self.context_window_source = 'unknown'
            self.context_ratio = None
        if not self._explicit_context_window:
            if self.model and self.model != self._last_model_for_window:
                if self._last_model_for_window:
                    self._model_peak_input = self.last_input_tokens
                    self._observed_compact_ceiling = None
                    self._observed_error_window = None
                    self._ratio_implied_samples.clear()
                    self._sawtooth_prev_input = self.last_input_tokens
                    self._sawtooth_climb_steps = 0
                self._last_model_for_window = self.model
            if self.model:
                win, src = resolve_context_window(
                    self.adapter, self.model, cwd=self.cwd,
                    cmdline_window=cmdline_window,
                    ctx_store=self._ctx_store,
                    allow_runtime=allow_runtime,
                    current_input=cur_peak,
                    provider=str(self.live_params.get('provider') or ''),
                )
                candidates = []
                if win and src != 'unknown':
                    candidates.append((CONTEXT_WINDOW_SOURCE_RANK.get(src, 0), 10, win, src))
                if self._observed_error_window:
                    candidates.append((CONTEXT_WINDOW_SOURCE_RANK['error_limit'], 9, self._observed_error_window, 'error_limit'))
                if self._observed_compact_ceiling and cur_peak <= int(self._observed_compact_ceiling * 1.15):
                    candidates.append((CONTEXT_WINDOW_SOURCE_RANK['compaction'], 5, self._observed_compact_ceiling, 'compaction'))
                if len(self._ratio_implied_samples) >= 2:
                    s_list = list(self._ratio_implied_samples)
                    s_min, s_max = min(s_list), max(s_list)
                    if s_min > 0 and (s_max - s_min) / float(s_max) <= 0.025:
                        derived = int(round(sum(s_list) / len(s_list)))
                        candidates.append((CONTEXT_WINDOW_SOURCE_RANK['derived_ratio'], 4, derived, 'derived_ratio'))
                if candidates:
                    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
                    _, _, self.context_window, self.context_window_source = candidates[0]
                else:
                    self.context_window = None
                    self.context_window_source = 'unknown'
        stored_peak = 0
        if self._ctx_store is not None and self.model:
            rec = self._ctx_store.get_record(self.adapter.key, self.model)
            stored_peak = int(rec.get('peakInputTokens') or 0)
        observed_peak_input = max(cur_peak, stored_peak) or None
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
            'context_window_source': self.context_window_source,
            'context_window_semantic': CWS.source_semantic(self.context_window_source),
            'observed_peak_input': observed_peak_input,
            'live_params': dict(self.live_params),
            'running': bool(running),
            'process_running': bool(process_running),
            'process_status': process_status,
            'task_status': task_status,
            'task_error': self.turn_error,
            'task_error_code': self.turn_error_code,
            'task_error_kind': self.turn_error_kind,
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
            'compactions': self._compaction_count,
            'context_series': [
                [round(ts, 3), round(min(100.0, max(0.0,
                    (r_ov * 100.0) if r_ov is not None
                    else (tok / float(self.context_window) * 100.0))), 2)]
                for ts, tok, r_ov in list(self.context_history)[-60:]
                if (r_ov is not None) or (self.context_window and tok)
            ],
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
                 on_refresh=None, ctx_store=None):
        self.adapters = tuple(adapters)
        self.interval = interval
        self.discovery_interval = discovery_interval
        self.session_window = session_window
        self.sessions_per_adapter = sessions_per_adapter
        self._on_refresh = on_refresh
        self._ctx_store = ctx_store if ctx_store is not None else CWS.ContextWindowStore(':memory:')
        self._history_hydrated_keys = set()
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

    def set_ctx_store(self, ctx_store):
        """Attach a persistent ContextWindowStore without changing constructor kwargs."""
        if ctx_store is None:
            return
        with self._lock:
            self._ctx_store = ctx_store
            self._history_hydrated_keys.clear()
            for st in self._states.values():
                st._ctx_store = ctx_store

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

    def _resolve_scan_roots(self, adapter, proc=None):
        """Return deduplicated (root_path, sessions_subdir) pairs honoring live process flags & standard env vars."""
        candidates = []
        proc = proc or {}
        if adapter.key == 'doubao':
            for raw_udd in proc.get('user_data_dirs') or ():
                if raw_udd:
                    candidates.append((Path(raw_udd), ''))
            # Portable / custom-dir Doubao install: check sibling <InstallRoot>/User Data
            for raw_exe in proc.get('exes') or ([proc['exe']] if proc.get('exe') else []):
                if not raw_exe:
                    continue
                try:
                    exe_p = Path(raw_exe)
                    for ancestor in (exe_p.parent, exe_p.parent.parent, exe_p.parent.parent.parent):
                        sib = ancestor / 'User Data'
                        if sib.is_dir():
                            candidates.append((sib, ''))
                            break
                except OSError:
                    pass
        if adapter.root is None or adapter.allow_env_roots:
            env_roots = _env_data_roots_for(adapter.key, adapter.sessions_subdir)
            if env_roots:
                candidates.extend(env_roots)
        if not candidates or adapter.root is not None:
            candidates.append((adapter.data_root, adapter.sessions_subdir))
        seen = set()
        unique = []
        for root_p, subdir in candidates:
            try:
                norm_root = str(root_p.resolve()).lower()
            except OSError:
                norm_root = str(root_p).lower()
            sig = (norm_root, str(subdir or '').replace('\\', '/').lower())
            if sig in seen:
                continue
            seen.add(sig)
            unique.append((Path(root_p), subdir))
        return unique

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
                    scan_roots = self._resolve_scan_roots(adapter, proc)
                    rows = []
                    seen_paths = set()
                    for s_root, s_subdir in scan_roots:
                        for row in scan_sessions(s_root, self.session_window,
                                                 self.sessions_per_adapter, active_ids,
                                                 s_subdir, adapter.session_id_sep,
                                                 adapter.session_glob, recent_ids=recent_ids):
                            rp = str(row['path']).lower()
                            if rp not in seen_paths:
                                seen_paths.add(rp)
                                rows.append(row)
                    if len(scan_roots) > 1 and rows:
                        rows.sort(key=lambda r: (r['active'], r['mtime']), reverse=True)
                        if self.sessions_per_adapter:
                            keep_active = [r for r in rows if r['active']]
                            rest = [r for r in rows if not r['active']]
                            rows = keep_active + rest[:max(0, self.sessions_per_adapter - len(keep_active))]
                    if adapter.key == 'trae-cn':
                        trae_cli_root = Path.home() / '.trae' / 'cli'
                        if (trae_cli_root / 'sessions').is_dir():
                            rows.extend(scan_sessions(
                                trae_cli_root, self.session_window,
                                self.sessions_per_adapter, active_ids,
                                'sessions', '', '*/*/*/rollout-*.jsonl',
                                recent_ids=recent_ids))
                            rows.sort(key=lambda r: (r['active'], r['mtime']), reverse=True)
                            rows = rows[:self.sessions_per_adapter]
                    scanned[adapter.key] = rows
                    for row in rows:
                        key = (adapter.key, str(row['path']))
                        state = self._states.get(key)
                        if state is None:
                            state = SessionState(adapter, row['path'], row['project'],
                                                 row['session_id'], ctx_store=self._ctx_store)
                            self._states[key] = state
                        state.read_new()
                self._scanned = scanned
                self._sqlite_sessions = sqlite_sessions
                # One-time fast history hydration for adapters whose active model still lacks a known window
                for adapter in self.adapters:
                    if adapter.sqlite_db:
                        continue
                    for row in scanned.get(adapter.key, []):
                        st = self._states.get((adapter.key, str(row['path'])))
                        if st is None or st._explicit_context_window or not st.model or st.model == '—':
                            continue
                        h_key = (adapter.key, CWS.normalize_model_key(st.model, keep_tag=(adapter.key == 'ollama')))
                        if h_key in self._history_hydrated_keys:
                            continue
                        self._history_hydrated_keys.add(h_key)
                        w_chk, _s_chk = resolve_context_window(
                            adapter, st.model, cwd=st.cwd,
                            cmdline_window=(processes.get(adapter.key) or {}).get('cmdline_window'),
                            ctx_store=self._ctx_store,
                            current_input=max(st._model_peak_input, st.last_input_tokens),
                        )
                        if w_chk is None:
                            self.scan_history_for_context(adapter.key, st.model, max_sessions=20, time_budget=1.5)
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
        """Read-only snapshot of recent OpenCode / Phanthy sessions from opencode.db."""
        import contextlib
        import sqlite3
        db = None
        for root_p, _sub in self._resolve_scan_roots(adapter, proc):
            cand = root_p / adapter.sqlite_db
            if cand.is_file():
                db = cand
                break
        if db is None and adapter.key == 'phanthy':
            cand = Path.home() / '.local' / 'share' / 'phanthy-codeo' / adapter.sqlite_db
            if cand.is_file():
                db = cand
        if db is None or not db.is_file():
            return []
        cutoff_ms = (now - self.session_window) * 1000.0
        items = []
        is_v1 = False
        try:
            with contextlib.closing(sqlite3.connect(
                    f'file:{db.as_posix()}?mode=ro', uri=True, timeout=2.0)) as con:
                has_v2 = bool(con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='session_v2'"
                ).fetchone())
                idle_by_session = {}
                if has_v2:
                    v2_cols = {c[1] for c in con.execute('PRAGMA table_info(session_v2)').fetchall()}
                    reas_expr = 'tokens_reasoning' if 'tokens_reasoning' in v2_cols else '0'
                    cw_expr = 'tokens_cache_write' if 'tokens_cache_write' in v2_cols else '0'
                    rows = con.execute(
                        'SELECT id, directory, title, model, agent, tokens_input, '
                        f'tokens_output, {reas_expr}, tokens_cache_read, {cw_expr}, cost, '
                        'time_created, time_updated, time_busy, time_idle, idle_outcome '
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
                        try:
                            idle_row = con.execute(
                                "SELECT time_created, data FROM session_message "
                                "WHERE session_id=? AND type='idle' ORDER BY seq DESC LIMIT 1",
                                (sid,)).fetchone()
                            if idle_row:
                                idle_by_session[sid] = idle_row
                        except Exception:
                            pass
                else:
                    is_v1 = True
                    rows = con.execute(
                        'SELECT id, directory, title, model, agent, tokens_input, '
                        'tokens_output, 0, tokens_cache_read, 0, cost, time_created, '
                        'time_updated, NULL, NULL, NULL '
                        'FROM session ORDER BY time_updated DESC LIMIT ?',
                        (int(self.sessions_per_adapter or 6),)).fetchall()
                    msg_by_session = {}
                    for (sid, *_rest) in rows:
                        try:
                            msgs = con.execute(
                                "SELECT time_created, time_updated, data FROM message "
                                "WHERE session_id=? ORDER BY time_created DESC LIMIT 12",
                                (sid,)).fetchall()
                            msg_by_session[sid] = [
                                m for m in msgs
                                if isinstance(m[2], str) and '"role":"assistant"' in m[2]
                            ][:8]
                        except Exception:
                            msg_by_session[sid] = []
        except Exception:
            return []
        for row in rows:
            (sid, directory, title, model_raw, agent_mode, t_in, t_out, t_reas,
             t_cache, t_cache_write, cost, t_created, t_updated, t_busy, t_idle, outcome) = row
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
            # Extract real per-request output speed, latest prompt context & tool calls from assistant messages
            gen_samples = []
            latest_ctx_input = 0
            latest_cache_read = None
            latest_cache_input = None
            tool_counts = Counter()
            cat_counts = Counter()
            tool_ok = 0
            tool_fail = 0
            tool_pending = []
            last_tool_name = ''
            last_err_text = ''
            recent_tools = []
            oc_msg_error = None
            for m_created, m_updated, m_raw in reversed(msg_by_session.get(sid) or []):
                try:
                    m_data = json.loads(m_raw) if isinstance(m_raw, str) else {}
                except ValueError:
                    continue
                if m_data.get('error'):
                    oc_msg_error = m_data.get('error')
                t_info = m_data.get('time') if isinstance(m_data.get('time'), dict) else {}
                t0 = to_epoch(t_info.get('created') or m_created)
                t1 = to_epoch(t_info.get('completed') or t_info.get('streamed') or m_updated)
                toks = m_data.get('tokens') if isinstance(m_data.get('tokens'), dict) else {}
                out_m = _safe_int(toks.get('output')) + _safe_int(toks.get('reasoning'))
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
                for part in m_data.get('content') or []:
                    if not isinstance(part, dict) or part.get('type') != 'tool':
                        continue
                    tname = str(part.get('name') or 'tool')
                    cat = classify_tool(tname)
                    tool_counts[tname] += 1
                    cat_counts[cat] += 1
                    last_tool_name = tname
                    st_obj = part.get('state') if isinstance(part.get('state'), dict) else {}
                    st_name = str(st_obj.get('status') or '').lower()
                    meta = st_obj.get('metadata') if isinstance(st_obj.get('metadata'), dict) else {}
                    exit_code = meta.get('exit')
                    detail = tool_detail(st_obj.get('input'))
                    if st_name in ('pending', 'running'):
                        tool_pending.append({
                            'name': tname, 'detail': detail,
                            'category': cat, 'category_label': CATEGORY_LABELS.get(cat, cat),
                            'start': t0, 'started': None, 'elapsed_seconds': (now - t0) if t0 else 0.0,
                        })
                        recent_tools.append({'name': tname, 'detail': detail, 'status': 'running', 'category': cat})
                    elif st_name in ('error', 'failed') or (isinstance(exit_code, int) and exit_code != 0):
                        tool_fail += 1
                        err_txt = preview(st_obj.get('error') or st_obj.get('content') or f'exit {exit_code}', 200)
                        last_err_text = f'{tname}: {err_txt}'.strip()
                        recent_tools.append({'name': tname, 'detail': detail, 'status': 'error', 'category': cat})
                    else:
                        tool_ok += 1
                        recent_tools.append({'name': tname, 'detail': detail, 'status': 'success', 'category': cat})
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
            oc_err_limit = CWS.extract_error_context_limit(oc_msg_error)
            if oc_err_limit and self._ctx_store is not None and model_id and model_id != '—':
                self._ctx_store.record_error_limit(adapter.key, model_id, oc_err_limit, observed_at=updated_s or now)
            if latest_ctx_input and self._ctx_store is not None and model_id and model_id != '—':
                self._ctx_store.record_peak(adapter.key, model_id, latest_ctx_input, observed_at=updated_s or now)
            ctx_win, ctx_src = resolve_context_window(
                adapter, model_id, cwd=str(directory or ''),
                cmdline_window=(proc or {}).get('cmdline_window'),
                ctx_store=self._ctx_store,
                allow_runtime=bool(process_running),
                current_input=latest_ctx_input,
                provider=provider,
            )
            busy_s = to_epoch(t_busy)
            idle_s = to_epoch(t_idle)
            is_busy = bool(busy_s and (not idle_s or busy_s > idle_s))

            # Inspect OpenCode v2 terminal outcome & error payload from idle message / session_v2.idle_outcome
            idle_err_obj = None
            idle_outcome_str = str(outcome or '').strip().lower()
            idle_ts = idle_s or updated_s
            if sid in idle_by_session:
                _it, _iraw = idle_by_session[sid]
                idle_ts = to_epoch(_it) or idle_ts
                try:
                    _idata = json.loads(_iraw) if isinstance(_iraw, str) else {}
                except ValueError:
                    _idata = {}
                if _idata.get('outcome') and not idle_outcome_str:
                    idle_outcome_str = str(_idata.get('outcome')).strip().lower()
                if _idata.get('error'):
                    idle_err_obj = _idata.get('error')

            raw_turn_err = idle_err_obj or oc_msg_error
            oc_task_status = ''
            oc_task_error = ''
            oc_task_error_code = ''
            oc_task_error_kind = ''
            oc_api_errors = 0
            oc_events = []
            if not is_busy and (
                raw_turn_err is not None
                or idle_outcome_str in ('failed', 'error', 'timeout', 'cancelled', 'canceled', 'aborted', 'interrupted')
            ):
                oc_task_status, oc_task_error_code, oc_task_error_kind, oc_task_error = SessionState._classify_turn_error(
                    raw_turn_err,
                    raw_status=idle_outcome_str,
                    default_cancelled=(idle_outcome_str in ('cancelled', 'canceled', 'aborted', 'interrupted')),
                )
                oc_task_error = preview(oc_task_error, 240)
                if oc_task_status != 'cancelled':
                    oc_api_errors = 1
                last_err_text = oc_task_error
                oc_events.append({'seq': 1, 'ts': idle_ts or now, 'kind': 'error', 'text': oc_task_error})
            elif not is_busy and idle_outcome_str in ('succeeded', 'completed', 'ok'):
                oc_task_status = 'completed'

            session_running = bool(
                process_running
                and oc_task_status not in ('failed', 'timeout', 'cancelled')
                and (is_busy or bool(tool_pending) or (updated_s and now - updated_s <= ACTIVE_SESSION_GRACE_SECONDS))
            )
            age = (now - updated_s) if updated_s else None
            if oc_task_status in ('failed', 'timeout', 'cancelled'):
                status = oc_task_status
            elif not process_running:
                status = 'completed' if oc_task_status == 'completed' else 'offline'
            elif tool_pending:
                status = 'tool'
            elif is_busy:
                status = 'thinking'
            elif session_running and age is not None and age <= 120:
                status = 'waiting'
            elif not session_running:
                status = 'completed' if oc_task_status == 'completed' else 'ended'
            else:
                status = 'idle'

            live_params = {'protocol': 'Phanthy CLI' if adapter.key == 'phanthy' else 'OpenCode Agent SDK'}
            if provider:
                live_params['provider'] = 'OpenCode Go' if provider == 'opencode-go' else provider
            if agent_mode:
                live_params['agent_mode'] = str(agent_mode)
            oc_in_raw = _safe_int(t_in)
            oc_cache = _safe_int(t_cache) if t_cache is not None else None
            oc_cw = _safe_int(t_cache_write)
            # OpenCode v2 stores non-cached tokens_input separately from tokens_cache_read/write;
            # full prompt input is their sum (matching per-message prompt_m = input + cache.read + cache.write).
            oc_in_total = (oc_in_raw + (oc_cache or 0) + oc_cw) if (not is_v1 and oc_cache is not None) else oc_in_raw
            oc_out_total = _safe_int(t_out) + _safe_int(t_reas)
            last_in = latest_ctx_input or oc_in_total
            ctx_ratio = (last_in / float(ctx_win)) if (ctx_win and last_in) else None
            oc_last_rate = (
                round(min(1.0, max(0.0, latest_cache_read / latest_cache_input)), 4)
                if (latest_cache_read is not None and latest_cache_input)
                else None
            )
            oc_avg_rate = (
                round(min(1.0, max(0.0, oc_cache / oc_in_total)), 4)
                if (oc_cache is not None and oc_in_total > 0 and 0 <= oc_cache <= oc_in_total)
                else None
            )
            oc_peak = latest_ctx_input or oc_in_total
            if self._ctx_store is not None and model_id and model_id != '—':
                oc_rec = self._ctx_store.get_record(adapter.key, model_id)
                oc_peak = max(oc_peak, int(oc_rec.get('peakInputTokens') or 0))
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
                'context_window_source': ctx_src,
                'context_window_semantic': CWS.source_semantic(ctx_src),
                'observed_peak_input': oc_peak or None,
                'live_params': live_params,
                'running': session_running,
                'process_running': bool(process_running),
                'process_status': 'running' if process_running else 'exited',
                'task_status': oc_task_status or ('running' if session_running else 'idle'),
                'task_error': oc_task_error,
                'task_error_code': oc_task_error_code,
                'task_error_kind': oc_task_error_kind,
                'status': status,
                'status_text': STATUS_TEXT.get(status, status),
                'age_seconds': age,
                'generating': is_busy and process_running,
                'generating_seconds': (max(0.0, now - busy_s) if is_busy and busy_s else None),
                'started_at': created_s,
                'last_event_at': updated_s,
                'turns': max(len(gen_samples), 1 if oc_out_total > 0 else 0),
                'prompts': max(len(gen_samples), 1 if oc_in_total > 0 else 0),
                'tool_calls': sum(tool_counts.values()),
                'tool_errors': tool_fail + oc_api_errors,
                'tool_successes': tool_ok,
                'tool_failures': tool_fail, 'api_errors': oc_api_errors, 'tool_busy_seconds': 0.0,
                'tool_avg_seconds': None, 'repeat_calls': 0, 'last_error': last_err_text,
                'last_tool': last_tool_name,
                'tools': dict(tool_counts), 'categories': dict(cat_counts),
                'input_tokens': oc_in_total, 'output_tokens': oc_out_total,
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
                'credits': None, 'pending': tool_pending, 'recent_tools': recent_tools[-12:], 'events': oc_events,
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
            'context_window_source': 'unknown',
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
            'context_window': None, 'context_window_source': 'unknown', 'live_params': {}, 'status': 'offline',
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
                item = state.snapshot(
                    now, session_running, running,
                    allow_runtime=bool(running),
                    cmdline_window=proc.get('cmdline_window'),
                )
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
            eff_roots = self._resolve_scan_roots(adapter, proc)
            display_root = str(eff_roots[0][0]) if eff_roots else str(adapter.data_root)
            sources.append({
                'key': adapter.key,
                'label': dyn_label,
                'edition': adapter.edition,
                'accent': adapter.accent,
                'kind': dyn_kind,
                'runtime_channel': runtime_channel,
                'desktop_running': desktop_running,
                'cli_running': cli_running,
                'root': display_root,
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
                'context_window_source': primary.get('context_window_source', 'unknown') if primary else 'unknown',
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

    def scan_history_for_context(self, adapter_key, model='', *, max_sessions=24, max_age_seconds=30 * 86400, time_budget=2.5):
        """Read-only bounded history scan to hydrate cross-session compaction, error limits, and peak input."""
        akey = CWS.normalize_agent_key(adapter_key)
        adapter = next((a for a in self.adapters if a.key == akey), None)
        if adapter is None or adapter.sqlite_db:
            return {'scanned': 0, 'compactionsFound': 0, 'errorLimitsFound': 0}
        started = time.monotonic()
        with self._lock:
            proc = (self._processes or {}).get(adapter.key) or {}
            scan_roots = self._resolve_scan_roots(adapter, proc)
        rows = []
        seen = set()
        for s_root, s_subdir in scan_roots:
            for row in scan_sessions(
                s_root, max_age_seconds, max_sessions, set(),
                s_subdir, adapter.session_id_sep, adapter.session_glob,
            ):
                rp = str(row['path']).lower()
                if rp not in seen:
                    seen.add(rp)
                    rows.append(row)
        rows.sort(key=lambda r: r['mtime'], reverse=True)
        rows = rows[:max(1, int(max_sessions))]
        scanned = 0
        compactions_found = 0
        errors_found = 0
        wanted_keys = set(CWS.model_lookup_keys(akey, model)) if model else set()
        for row in rows:
            if time_budget and (time.monotonic() - started) >= float(time_budget):
                break
            st = SessionState(adapter, row['path'], row['project'], row['session_id'], ctx_store=self._ctx_store)
            try:
                st.read_new()
            except Exception:
                continue
            scanned += 1
            if not st.model or st.model == '—':
                continue
            if wanted_keys and not (wanted_keys & set(CWS.model_lookup_keys(akey, st.model))):
                continue
            peak = max(st._model_peak_input, st.last_input_tokens)
            if peak > 0:
                self._ctx_store.record_peak(akey, st.model, peak, observed_at=st.last_ts or row['mtime'])
            if st._observed_compact_ceiling:
                if self._ctx_store.record_compaction(akey, st.model, st._observed_compact_ceiling, observed_at=st._last_compaction_at or row['mtime']):
                    compactions_found += 1
            if st._observed_error_window:
                if self._ctx_store.record_error_limit(akey, st.model, st._observed_error_window, observed_at=st.last_error_ts or row['mtime']):
                    errors_found += 1
        return {
            'scanned': scanned,
            'compactionsFound': compactions_found,
            'errorLimitsFound': errors_found,
        }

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
