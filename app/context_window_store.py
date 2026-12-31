"""Unified real-signal context window provenance, extraction, and persistent observation store.

Strict honesty contract:
- NEVER guesses or hardcodes per-model / per-adapter context limits.
- Every window value carries an explicit provenance source key and rank.
- Persists only numeric observations, normalized agent/model keys, endpoint host,
  and short structured source labels; NEVER stores secrets, headers, or raw prompt/error text.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

# ------------------------------------------------------------------ Source taxonomy

SOURCE_LABELS: dict[str, str] = {
    'log': '日志上报',
    'runtime': '运行态实读',
    'env': '环境变量',
    'config': '客户端配置',
    'error_limit': '超限报错',
    'probed': '主动实测',
    'reported': '实测',
    'user_override': '手动校准',
    'endpoint': '接口目录',
    'compaction': '压缩观测',
    'derived_ratio': '占比反推',
    'unknown': '未设置',
}

SOURCE_SHORT_LABELS: dict[str, str] = {
    'log': '日志',
    'runtime': '运行态',
    'env': '环境变量',
    'config': '配置',
    'error_limit': '报错提取',
    'probed': '实测',
    'reported': '实测',
    'user_override': '手动校准',
    'endpoint': '目录',
    'compaction': '压缩观测',
    'derived_ratio': '占比反推',
    'unknown': '未设置',
}

SOURCE_RANK: dict[str, int] = {
    'log': 6,
    'runtime': 5,
    'env': 4,
    'config': 4,
    'error_limit': 4,
    'probed': 4,
    'reported': 4,
    'user_override': 3,
    'endpoint': 3,
    'compaction': 2,
    'derived_ratio': 2,
    'unknown': 0,
}

MIN_VALID_WINDOW = 4_096
MAX_VALID_WINDOW = 10_000_000
MIN_COMPACTION_OBSERVATION = 32_000


def source_rank(source: str | None) -> int:
    return SOURCE_RANK.get(str(source or '').strip(), 0)


def source_label(source: str | None) -> str:
    key = str(source or '').strip() or 'unknown'
    return SOURCE_LABELS.get(key, key)


def source_semantic(source: str | None) -> str:
    key = str(source or '').strip() or 'unknown'
    if key == 'unknown':
        return 'unknown'
    if key == 'compaction':
        return 'compaction'
    return 'capacity'


def _safe_window_int(raw: Any, *, minimum: int = MIN_VALID_WINDOW) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = int(round(raw))
        return val if minimum <= val <= MAX_VALID_WINDOW else None
    text = str(raw).strip().replace(',', '').replace('_', '')
    if not text:
        return None
    m_unit = re.fullmatch(r'(\d+(?:\.\d+)?)\s*([kKmM])', text)
    if m_unit:
        num = float(m_unit.group(1))
        mult = 1_000_000 if m_unit.group(2).lower() == 'm' else 1_000
        val = int(round(num * mult))
        return val if minimum <= val <= MAX_VALID_WINDOW else None
    try:
        val = int(float(text))
    except (TypeError, ValueError):
        return None
    return val if minimum <= val <= MAX_VALID_WINDOW else None


def normalize_agent_key(agent: str | None) -> str:
    return str(agent or '').strip().lower()


def normalize_model_key(model: str | None, *, keep_tag: bool = False) -> str:
    raw = str(model or '').strip().lower()
    if not raw or raw == '—':
        return ''
    if '/' in raw:
        raw = raw.split('/', 1)[1]
    if not keep_tag and ':' in raw:
        raw = raw.split(':', 1)[1]
    return raw.strip()


def model_lookup_keys(agent: str | None, model: str | None) -> tuple[str, ...]:
    """Return ordered lookup keys without losing explicit context suffixes like [1m] or Ollama tags."""
    raw = str(model or '').strip().lower()
    if not raw or raw == '—':
        return ()
    akey = normalize_agent_key(agent)
    keys: list[str] = []
    if akey == 'ollama':
        base = raw.split('/', 1)[1] if '/' in raw else raw
        for cand in (base, base.removesuffix(':latest') if base.endswith(':latest') else f'{base}:latest'):
            if cand and cand not in keys:
                keys.append(cand)
        return tuple(keys)
    no_slash = raw.split('/', 1)[1] if '/' in raw else raw
    no_colon = no_slash.split(':', 1)[1] if ':' in no_slash else no_slash
    for cand in (raw, no_slash, no_colon):
        if cand and cand not in keys:
            keys.append(cand)
    return tuple(keys)


def endpoint_host_key(endpoint: str | None) -> str:
    raw = str(endpoint or '').strip()
    if not raw:
        return ''
    try:
        parsed = urllib.parse.urlparse(raw if '://' in raw else f'http://{raw}')
    except ValueError:
        return ''
    if not parsed.hostname:
        return ''
    scheme = (parsed.scheme or 'https').lower()
    host = parsed.hostname.lower()
    port = parsed.port
    if port and not ((scheme == 'http' and port == 80) or (scheme == 'https' and port == 443)):
        return f'{scheme}://{host}:{port}'
    return f'{scheme}://{host}'


def _is_loopback_url(url: str | None) -> bool:
    raw = str(url or '').strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlparse(raw if '://' in raw else f'http://{raw}')
    except ValueError:
        return False
    host = (parsed.hostname or '').strip().lower()
    return host in ('127.0.0.1', 'localhost', '::1')


# ------------------------------------------------------------------ Error-limit extraction

def _flatten_error_text(raw: Any, *, depth: int = 0) -> str:
    if raw is None or depth > 4:
        return ''
    if isinstance(raw, str):
        return raw[:4096]
    if isinstance(raw, dict):
        parts = []
        for k in ('message', 'detail', 'error', 'reason', 'text', 'description'):
            if k in raw and raw[k] is not None:
                s = _flatten_error_text(raw[k], depth=depth + 1)
                if s:
                    parts.append(s)
        return ' '.join(parts)[:4096]
    if isinstance(raw, (list, tuple)):
        return ' '.join(_flatten_error_text(item, depth=depth + 1) for item in raw[:6])[:4096]
    return str(raw)[:4096]


_OUTPUT_ONLY_RE = re.compile(
    r'\b(?:max_output_tokens|max_completion_tokens|output\s+token\s+limit|completion\s+tokens?\s+(?:limit|exceeds?))\b',
    re.I,
)
_CONTEXT_HINT_RE = re.compile(
    r'(?:context\s*(?:length|window|limit|size)|prompt\s+is\s+too\s+long|input\s+token\s+count|too\s+many\s+tokens|'
    r'上下文(?:长度|窗口|超限|超出)|输入\s*token)',
    re.I,
)

_ERROR_LIMIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Anthropic: "prompt is too long: 205000 tokens > 200000 maximum"
    re.compile(r'prompt\s+is\s+too\s+long\s*:\s*[\d,]+\s*tokens?\s*>\s*([\d,]+)\s*(?:maximum|max|limit)?', re.I),
    # Gemini: "The input token count (1,632,254) exceeds the maximum number of tokens allowed (1,048,576)."
    re.compile(r'input\s+token\s+count\s*\([\d,]+\)\s*exceeds\s+the\s+maximum\s+(?:number\s+of\s+)?tokens?\s+allowed\s*\(([\d,]+)\)', re.I),
    # OpenAI / vLLM / SGLang / DeepSeek / LiteLLM:
    # "This model's maximum context length is 131072 tokens."
    re.compile(r'max(?:imum)?\s+context\s+(?:length|window|size|limit)\s*(?:is|of|:|=)\s*([\d,]+)\s*(?:tokens?)?', re.I),
    # "exceeds the model's context window (200000)" / "context window of 200,000 tokens"
    re.compile(r'context\s+(?:window|length|limit)\s*(?:of\s*|is\s*|\()\s*([\d,]+)\s*(?:tokens?)?\)?', re.I),
    # Generic: "input tokens (X) > max context (Y)" / "tokens (X) exceeds limit (Y)" when context hint present
    re.compile(r'(?:prompt|input|request)\s+tokens?\s*\(?[\d,]+\)?\s*(?:>|exceeds?)\s*(?:the\s+)?(?:max(?:imum)?\s+)?(?:allowed\s+)?(?:limit\s*(?:of\s*)?)?\(?([\d,]+)\)?', re.I),
    # Chinese providers: "上下文长度超过上限 128000" / "最大上下文窗口为 200,000"
    re.compile(r'(?:最大)?上下文(?:长度|窗口|容量|限制)[^\d]{0,16}(?:上限|最大|限制|为|是|:|：)\s*([\d,]+)', re.I),
)


def extract_error_context_limit(raw_error: Any) -> int | None:
    """Extract an exact integer context window ceiling from an upstream context-overflow error."""
    text = _flatten_error_text(raw_error).strip()
    if not text:
        return None
    if not _CONTEXT_HINT_RE.search(text):
        return None
    if _OUTPUT_ONLY_RE.search(text) and 'context' not in text.lower() and 'prompt is too long' not in text.lower() and '上下文' not in text:
        return None
    for pat in _ERROR_LIMIT_PATTERNS:
        m = pat.search(text)
        if m:
            val = _safe_window_int(m.group(1))
            if val is not None:
                return val
    return None


# ------------------------------------------------------------------ Process cmdline extraction

_CMDLINE_DIRECT_FLAGS: frozenset[str] = frozenset({
    '--autocompact', '--auto-compact', '--auto-compact-window',
    '--context-window', '--context_window', '--model-context-window',
    '--max-context', '--max-context-tokens', '--max-context-size',
    '--num-ctx', '--ctx-size',
})


def _parse_bracket_window(model: str | None) -> int | None:
    raw = str(model or '').strip().lower()
    m = re.search(r'\[(\d+(?:\.\d+)?)\s*([km])\]', raw)
    if not m:
        return None
    num = float(m.group(1))
    mult = 1_000_000 if m.group(2) == 'm' else 1_000
    val = int(round(num * mult))
    return val if MIN_VALID_WINDOW <= val <= MAX_VALID_WINDOW else None


def extract_cmdline_context_window(
    adapter_key: str,
    cmdline: list[str] | tuple[str, ...] | None,
    *,
    model: str = '',
) -> int | None:
    """Extract explicit context window arguments passed on the live agent command line."""
    args = [str(a or '').strip() for a in (cmdline or ()) if str(a or '').strip()]
    if len(args) < 2:
        return None
    akey = normalize_agent_key(adapter_key)
    model_bracket: int | None = None
    i = 1
    while i < len(args):
        tok = args[i]
        low = tok.lower()
        # Direct --flag=value or --flag value
        if '=' in tok and tok.startswith('-'):
            flag, val = tok.split('=', 1)
            f_low = flag.lower()
            if f_low in _CMDLINE_DIRECT_FLAGS:
                parsed = _safe_window_int(val.strip('"\''))
                if parsed is not None:
                    return parsed
            elif f_low in ('--model', '-m'):
                bw = _parse_bracket_window(val.strip('"\''))
                if bw is not None:
                    model_bracket = bw
        elif low in _CMDLINE_DIRECT_FLAGS and i + 1 < len(args):
            parsed = _safe_window_int(args[i + 1].strip('"\''))
            if parsed is not None:
                return parsed
            i += 1
        elif low in ('--model', '-m') and i + 1 < len(args):
            bw = _parse_bracket_window(args[i + 1].strip('"\''))
            if bw is not None:
                model_bracket = bw
            i += 1
        # Codex `-c model_context_window=256000` / `--config model_context_window=256000`
        elif low in ('-c', '--config') and i + 1 < len(args):
            nxt = args[i + 1].strip().strip('"\'')
            if '=' in nxt:
                ck, cv = [p.strip() for p in nxt.split('=', 1)]
                if ck.lower() in ('model_context_window', 'model_auto_compact_token_limit', 'context_window'):
                    parsed = _safe_window_int(cv.strip('"\''))
                    if parsed is not None:
                        return parsed
            elif akey in ('llama', 'llamacpp', 'llama-server'):
                parsed = _safe_window_int(nxt)
                if parsed is not None:
                    return parsed
            i += 1
        i += 1
    if model_bracket is not None:
        if not model or _parse_bracket_window(model) in (None, model_bracket):
            return model_bracket
    return None


# ------------------------------------------------------------------ Project-level cwd config & OpenCode local cache

_FILE_CACHE_LOCK = threading.Lock()
_FILE_CACHE: dict[tuple[str, str], tuple[Any, Any]] = {}


def _strip_jsonc(text: str) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    in_str, esc = False, False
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


def _read_json_lenient(path: Path) -> Any:
    try:
        raw = path.read_text(encoding='utf-8-sig')
    except OSError:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        try:
            cleaned = re.sub(r',(\s*[}\]])', r'\1', _strip_jsonc(raw))
            return json.loads(cleaned)
        except ValueError:
            return {}


def _extract_dict_window(obj: Any) -> int | None:
    if not isinstance(obj, dict):
        return None
    for key in (
        'contextWindow', 'context_window', 'model_context_window',
        'maxContextTokens', 'max_context_tokens', 'maxInputTokens',
        'max_input_tokens', 'max_context_size', 'autoCompactWindow',
        'autoCompactLimit', 'modelContextWindow', 'context_length',
        'inputTokenLimit', 'max_model_len',
    ):
        val = _safe_window_int(obj.get(key))
        if val is not None:
            return val
    lim = obj.get('limit')
    if isinstance(lim, dict):
        val = _safe_window_int(lim.get('context') or lim.get('contextWindow'))
        if val is not None:
            return val
    return None


def _extract_opencode_models_map(data: Any) -> dict[str, int]:
    windows: dict[str, int] = {}
    if not isinstance(data, dict):
        return windows

    def _index_models(prov_key: str, models_obj: Any) -> None:
        if isinstance(models_obj, dict):
            for mid, mcfg in models_obj.items():
                if not isinstance(mcfg, dict):
                    continue
                win = _extract_dict_window(mcfg)
                if win is None:
                    continue
                ms = str(mid).strip().lower()
                if not ms:
                    continue
                if prov_key:
                    windows.setdefault(f'{prov_key.lower()}/{ms}', win)
                windows.setdefault(ms, win)
                stripped = normalize_model_key(ms)
                if stripped:
                    windows.setdefault(stripped, win)
        elif isinstance(models_obj, list):
            for mcfg in models_obj:
                if not isinstance(mcfg, dict):
                    continue
                mid = str(mcfg.get('id') or mcfg.get('model') or '').strip().lower()
                win = _extract_dict_window(mcfg)
                if mid and win is not None:
                    if prov_key:
                        windows.setdefault(f'{prov_key.lower()}/{mid}', win)
                    windows.setdefault(mid, win)
                    stripped = normalize_model_key(mid)
                    if stripped:
                        windows.setdefault(stripped, win)

    # Shape 1: opencode.json { provider: { key: { models: ... } } }
    provs = data.get('provider') or data.get('providers')
    if isinstance(provs, dict):
        for pk, pv in provs.items():
            if isinstance(pv, dict):
                _index_models(str(pk), pv.get('models'))
    # Shape 2: models.dev cache { "<provider>": { "models": { "<model>": { "limit": { "context": N } } } } }
    for pk, pv in data.items():
        if pk in ('provider', 'providers', 'models') or not isinstance(pv, dict):
            continue
        if isinstance(pv.get('models'), (dict, list)):
            _index_models(str(pk), pv.get('models'))
    # Shape 3: flat { models: ... }
    if 'models' in data:
        _index_models('', data.get('models'))
    return windows


def read_project_context_window(adapter_key: str, cwd: str | Path | None, model: str = '') -> int | None:
    """Read workspace/project-local config overrides from the active session cwd."""
    if not cwd:
        return None
    try:
        base = Path(cwd)
        if not base.is_dir():
            return None
    except OSError:
        return None
    akey = normalize_agent_key(adapter_key)
    if akey == 'claude':
        paths = (base / '.claude' / 'settings.json', base / '.claude' / 'settings.local.json')
    elif akey in ('opencode', 'phanthy'):
        paths = (base / 'opencode.json', base / 'opencode.jsonc')
    elif akey == 'codex':
        paths = (base / '.codex' / 'config.toml',)
    elif akey == 'qoder':
        paths = (base / '.qoder' / 'settings.json',)
    else:
        return None

    existing: list[Path] = []
    stamp: list[tuple[str, int, int]] = []
    for p in paths:
        try:
            st = p.stat()
            existing.append(p)
            stamp.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    if not existing:
        return None

    cache_key = ('project_cfg', f'{akey}:{base}')
    stamp_key = tuple(stamp)
    with _FILE_CACHE_LOCK:
        cached = _FILE_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp_key:
            windows = cached[1]
        else:
            windows = {}
            explicit: int | None = None
            if akey == 'claude':
                for p in existing:
                    data = _read_json_lenient(p)
                    if not isinstance(data, dict):
                        continue
                    env = data.get('env') if isinstance(data.get('env'), dict) else {}
                    ew = _safe_window_int(env.get('CLAUDE_CODE_MAX_CONTEXT_TOKENS'))
                    if ew is not None:
                        explicit = ew
                    else:
                        cw = _extract_dict_window(data)
                        if cw is not None:
                            explicit = cw
            elif akey in ('opencode', 'phanthy'):
                for p in existing:
                    data = _read_json_lenient(p)
                    if not isinstance(data, dict):
                        continue
                    cw = _extract_dict_window(data)
                    if cw is not None and explicit is None:
                        explicit = cw
                    windows.update(_extract_opencode_models_map(data))
            elif akey == 'codex':
                try:
                    raw = existing[0].read_text(encoding='utf-8-sig', errors='replace')
                except OSError:
                    raw = ''
                in_section = False
                top_ctx = None
                compact_ctx = None
                for line in raw.splitlines():
                    s = line.split('#', 1)[0].strip()
                    if not s:
                        continue
                    if s.startswith('['):
                        in_section = True
                        continue
                    if not in_section and '=' in s:
                        k, v = [part.strip() for part in s.split('=', 1)]
                        if k == 'model_context_window':
                            val = _safe_window_int(v.strip('"\''))
                            if val is not None:
                                top_ctx = val
                        elif k == 'model_auto_compact_token_limit':
                            val = _safe_window_int(v.strip('"\''))
                            if val is not None:
                                compact_ctx = val
                explicit = top_ctx or compact_ctx
            elif akey == 'qoder':
                data = _read_json_lenient(existing[0])
                if isinstance(data, dict):
                    cw = _extract_dict_window(data)
                    if cw is not None:
                        explicit = cw
                    for prov in (data.get('providers') or {}).values():
                        if not isinstance(prov, dict):
                            continue
                        for item in prov.get('models') or []:
                            if isinstance(item, dict):
                                mid = normalize_model_key(item.get('model') or item.get('id'))
                                win = _extract_dict_window(item)
                                if mid and win is not None:
                                    windows[mid] = win
            if explicit is not None:
                windows['__explicit__'] = explicit
            _FILE_CACHE[cache_key] = (stamp_key, windows)

    if akey == 'claude' and '__explicit__' in windows:
        return windows['__explicit__']
    for k in model_lookup_keys(akey, model):
        if k in windows:
            return windows[k]
    return windows.get('__explicit__')


def read_opencode_local_catalog_window(
    data_root: Path | None,
    model: str,
    *,
    provider: str = '',
    allow_user_cache: bool = True,
) -> int | None:
    """Read OpenCode's real local models.dev cache JSON (zero network)."""
    if not model or str(model).strip() == '—':
        return None
    candidates: list[Path] = []
    if data_root is not None:
        candidates.append(Path(data_root) / 'models.json')
        candidates.append(Path(data_root) / 'cache' / 'models.json')
    if allow_user_cache:
        home = Path.home()
        candidates.append(home / '.cache' / 'opencode' / 'models.json')
        local_app = os.environ.get('LOCALAPPDATA', '').strip()
        if local_app:
            candidates.append(Path(local_app) / 'opencode' / 'cache' / 'models.json')

    keys: list[str] = []
    prov_l = str(provider or '').strip().lower()
    raw_l = str(model).strip().lower()
    norm_l = normalize_model_key(model)
    if prov_l and norm_l:
        keys.append(f'{prov_l}/{norm_l}')
    for cand in (raw_l, norm_l):
        if cand and cand not in keys:
            keys.append(cand)

    for path in candidates:
        try:
            st = path.stat()
        except OSError:
            continue
        stamp_key = (str(path), st.st_mtime_ns, st.st_size)
        cache_key = ('opencode_models_cache', str(path))
        with _FILE_CACHE_LOCK:
            cached = _FILE_CACHE.get(cache_key)
            if cached is not None and cached[0] == stamp_key:
                windows = cached[1]
            else:
                windows = _extract_opencode_models_map(_read_json_lenient(path))
                _FILE_CACHE[cache_key] = (stamp_key, windows)
        for k in keys:
            if k in windows:
                return windows[k]
    return None


# ------------------------------------------------------------------ Local loopback runtime query

_RUNTIME_CACHE_LOCK = threading.Lock()
_RUNTIME_CACHE: dict[tuple[str, str, str], tuple[float, int | None, str]] = {}
_RUNTIME_TTL_SECONDS = 8.0


def _loopback_http_json(
    url: str,
    *,
    method: str = 'GET',
    body: dict[str, Any] | None = None,
    timeout: float = 0.45,
) -> Any:
    if not _is_loopback_url(url):
        return None
    data = json.dumps(body).encode('utf-8') if body is not None else None
    headers = {'Accept': 'application/json', 'User-Agent': 'AgentBench-LocalRuntime/1.0'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, 'status', 200) != 200:
                return None
            raw = resp.read(512 * 1024)
        return json.loads(raw.decode('utf-8', errors='replace'))
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
        return None


def _ollama_names_match(candidate: str, wanted: str) -> bool:
    c = str(candidate or '').strip().lower()
    w = str(wanted or '').strip().lower()
    if not c or not w:
        return False
    if c == w:
        return True
    c_base = c.removesuffix(':latest')
    w_base = w.removesuffix(':latest')
    return c_base == w_base


def query_local_runtime_window(
    adapter_key: str,
    model: str,
    *,
    endpoint: str | None = None,
    timeout: float = 0.45,
    force: bool = False,
) -> tuple[int | None, str]:
    """Read real active context window from loopback-only local inference runtimes.

    Returns ``(window_or_None, detail_note)``. Strictly refuses non-loopback URLs.
    """
    if not model or str(model).strip() == '—':
        return None, ''
    akey = normalize_agent_key(adapter_key)
    base = str(endpoint or '').strip()
    if akey == 'ollama' and not base:
        host_env = os.environ.get('OLLAMA_HOST', '').strip()
        if host_env:
            base = host_env if '://' in host_env else f'http://{host_env}'
        else:
            base = 'http://127.0.0.1:11434'
    if not base or not _is_loopback_url(base):
        return None, ''

    parsed = urllib.parse.urlparse(base if '://' in base else f'http://{base}')
    origin = f'{parsed.scheme or "http"}://{parsed.netloc}'
    cache_key = (akey, origin.lower(), str(model).strip().lower())
    now_t = time.monotonic()
    if not force:
        with _RUNTIME_CACHE_LOCK:
            hit = _RUNTIME_CACHE.get(cache_key)
            if hit is not None and (now_t - hit[0]) < _RUNTIME_TTL_SECONDS:
                return hit[1], hit[2]

    win: int | None = None
    detail = ''

    if akey == 'ollama':
        # 1) Authoritative: live loaded VRAM/KV-cache context_length from GET /api/ps
        ps_data = _loopback_http_json(f'{origin}/api/ps', timeout=timeout)
        if isinstance(ps_data, dict):
            for entry in ps_data.get('models') or []:
                if not isinstance(entry, dict):
                    continue
                if _ollama_names_match(entry.get('name') or entry.get('model'), model):
                    val = _safe_window_int(entry.get('context_length'), minimum=1024)
                    if val is not None:
                        win = val
                        detail = 'Ollama /api/ps 运行态 KV Cache 上限'
                        break
        # 2) Fallback: explicit Modelfile `PARAMETER num_ctx` via POST /api/show
        #    (Do NOT treat GGUF architectural max as active num_ctx when Ollama defaults lower.)
        if win is None:
            show_data = _loopback_http_json(
                f'{origin}/api/show', method='POST', body={'model': str(model).strip()}, timeout=timeout,
            )
            if isinstance(show_data, dict):
                params_txt = str(show_data.get('parameters') or '')
                m_ctx = re.search(r'(?im)^\s*num_ctx\s+(\d+)', params_txt)
                if m_ctx:
                    val = _safe_window_int(m_ctx.group(1), minimum=1024)
                    if val is not None:
                        win = val
                        detail = 'Ollama /api/show 显式 num_ctx'
    else:
        # Generic local OpenAI-compatible / llama.cpp / vLLM / SGLang loopback server
        props = _loopback_http_json(f'{origin}/props', timeout=timeout)
        if isinstance(props, dict):
            dgs = props.get('default_generation_settings') if isinstance(props.get('default_generation_settings'), dict) else {}
            val = _safe_window_int(dgs.get('n_ctx') or props.get('n_ctx'), minimum=1024)
            if val is not None:
                win = val
                detail = '本地推理引擎 /props (n_ctx)'
        if win is None:
            models_data = _loopback_http_json(f'{origin}/v1/models', timeout=timeout)
            if isinstance(models_data, dict):
                wanted_keys = set(model_lookup_keys(akey, model))
                for item in models_data.get('data') or []:
                    if not isinstance(item, dict):
                        continue
                    item_keys = set(model_lookup_keys(akey, item.get('id')))
                    if wanted_keys & item_keys:
                        val = _extract_dict_window(item)
                        if val is not None:
                            win = val
                            detail = '本地推理引擎 /v1/models 运行态上限'
                            break

    with _RUNTIME_CACHE_LOCK:
        _RUNTIME_CACHE[cache_key] = (now_t, win, detail)
    return win, detail


# ------------------------------------------------------------------ Persistent SQLite Store

class ContextWindowStore:
    """Thread-safe persistent store for real context window observations, endpoint catalogs, and manual overrides."""

    def __init__(self, db_path: Path | str | None = None):
        self._lock = threading.RLock()
        self._memory = db_path is None or str(db_path) == ':memory:'
        self._db_path = ':memory:' if self._memory else str(Path(db_path).expanduser().resolve())
        self._mem_conn: sqlite3.Connection | None = None
        if self._memory:
            self._mem_conn = sqlite3.connect(':memory:', check_same_thread=False)
        else:
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self):
        if self._memory and self._mem_conn is not None:
            with self._mem_conn:
                yield self._mem_conn
            return
        conn = sqlite3.connect(self._db_path, timeout=15)
        try:
            conn.execute('PRAGMA journal_mode=WAL')
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as c:
            c.execute(
                'CREATE TABLE IF NOT EXISTS observed_context_windows ('
                'agent_key TEXT NOT NULL, '
                'model_key TEXT NOT NULL, '
                'raw_model TEXT NOT NULL DEFAULT "", '
                'compact_window INTEGER, '
                'compact_samples INTEGER NOT NULL DEFAULT 0, '
                'compact_updated_at REAL, '
                'error_window INTEGER, '
                'error_updated_at REAL, '
                'probed_window INTEGER, '
                'probed_detail TEXT NOT NULL DEFAULT "", '
                'probed_updated_at REAL, '
                'override_window INTEGER, '
                'override_note TEXT NOT NULL DEFAULT "", '
                'override_updated_at REAL, '
                'peak_input_tokens INTEGER NOT NULL DEFAULT 0, '
                'peak_updated_at REAL, '
                'updated_at REAL NOT NULL DEFAULT 0, '
                'PRIMARY KEY (agent_key, model_key))'
            )
            c.execute(
                'CREATE TABLE IF NOT EXISTS endpoint_model_catalog ('
                'endpoint_host TEXT NOT NULL, '
                'model_key TEXT NOT NULL, '
                'raw_model TEXT NOT NULL DEFAULT "", '
                'context_window INTEGER, '
                'max_output_tokens INTEGER, '
                'updated_at REAL NOT NULL DEFAULT 0, '
                'PRIMARY KEY (endpoint_host, model_key))'
            )

    def _primary_key(self, agent: str | None, model: str | None) -> tuple[str, str]:
        ak = normalize_agent_key(agent)
        keys = model_lookup_keys(ak, model)
        mk = keys[0] if keys else ''
        return ak, mk

    def _ensure_row(self, conn: sqlite3.Connection, ak: str, mk: str, raw_model: str, now_t: float) -> None:
        conn.execute(
            'INSERT OR IGNORE INTO observed_context_windows '
            '(agent_key, model_key, raw_model, updated_at) VALUES (?, ?, ?, ?)',
            (ak, mk, str(raw_model or '')[:160], now_t),
        )

    def record_peak(self, agent: str | None, model: str | None, input_tokens: int | None, *, observed_at: float | None = None) -> None:
        tok = int(input_tokens or 0) if isinstance(input_tokens, (int, float)) and not isinstance(input_tokens, bool) else 0
        if tok <= 0 or tok > MAX_VALID_WINDOW:
            return
        ak, mk = self._primary_key(agent, model)
        if not ak or not mk:
            return
        now_t = float(observed_at if observed_at is not None else time.time())
        with self._lock, self._connect() as c:
            self._ensure_row(c, ak, mk, str(model or ''), now_t)
            row = c.execute(
                'SELECT peak_input_tokens, compact_window FROM observed_context_windows WHERE agent_key=? AND model_key=?',
                (ak, mk),
            ).fetchone()
            cur_peak = int(row[0] or 0) if row else 0
            compact_w = row[1] if row else None
            new_peak = max(cur_peak, tok)
            # Self-invalidation guard: if a live session clearly exceeds the old
            # compaction ceiling by >15%, the old compaction ceiling is stale.
            new_compact = compact_w
            if isinstance(compact_w, int) and compact_w > 0 and new_peak > int(compact_w * 1.15):
                new_compact = None
            if new_peak != cur_peak or new_compact != compact_w:
                c.execute(
                    'UPDATE observed_context_windows '
                    'SET peak_input_tokens=?, peak_updated_at=?, compact_window=?, raw_model=?, updated_at=? '
                    'WHERE agent_key=? AND model_key=?',
                    (new_peak, now_t, new_compact, str(model or '')[:160], now_t, ak, mk),
                )

    def record_compaction(self, agent: str | None, model: str | None, pre_tokens: int | None, *, observed_at: float | None = None) -> bool:
        val = _safe_window_int(pre_tokens, minimum=MIN_COMPACTION_OBSERVATION)
        if val is None:
            return False
        ak, mk = self._primary_key(agent, model)
        if not ak or not mk:
            return False
        now_t = float(observed_at if observed_at is not None else time.time())
        with self._lock, self._connect() as c:
            self._ensure_row(c, ak, mk, str(model or ''), now_t)
            row = c.execute(
                'SELECT compact_window, compact_samples, peak_input_tokens FROM observed_context_windows WHERE agent_key=? AND model_key=?',
                (ak, mk),
            ).fetchone()
            cur_cw = row[0] if row else None
            samples = int(row[1] or 0) if row else 0
            cur_peak = int(row[2] or 0) if row else 0
            new_peak = max(cur_peak, val)
            # Reject an older lower compaction event if a verified live session already surpassed it by >15%.
            if new_peak > int(val * 1.15):
                c.execute(
                    'UPDATE observed_context_windows SET peak_input_tokens=?, peak_updated_at=?, updated_at=? '
                    'WHERE agent_key=? AND model_key=?',
                    (new_peak, now_t, now_t, ak, mk),
                )
                return False
            next_cw = max(int(cur_cw or 0), val)
            c.execute(
                'UPDATE observed_context_windows '
                'SET compact_window=?, compact_samples=?, compact_updated_at=?, '
                'peak_input_tokens=?, peak_updated_at=?, raw_model=?, updated_at=? '
                'WHERE agent_key=? AND model_key=?',
                (next_cw, samples + 1, now_t, new_peak, now_t, str(model or '')[:160], now_t, ak, mk),
            )
            return True

    def record_error_limit(self, agent: str | None, model: str | None, limit_tokens: int | None, *, observed_at: float | None = None) -> bool:
        val = _safe_window_int(limit_tokens)
        if val is None:
            return False
        ak, mk = self._primary_key(agent, model)
        if not ak or not mk:
            return False
        now_t = float(observed_at if observed_at is not None else time.time())
        with self._lock, self._connect() as c:
            self._ensure_row(c, ak, mk, str(model or ''), now_t)
            c.execute(
                'UPDATE observed_context_windows '
                'SET error_window=?, error_updated_at=?, raw_model=?, updated_at=? '
                'WHERE agent_key=? AND model_key=?',
                (val, now_t, str(model or '')[:160], now_t, ak, mk),
            )
            return True

    def record_probed_window(
        self,
        agent: str | None,
        model: str | None,
        window_tokens: int | None,
        *,
        detail: str = '',
        observed_at: float | None = None,
    ) -> bool:
        val = _safe_window_int(window_tokens)
        if val is None:
            return False
        ak, mk = self._primary_key(agent, model)
        if not ak or not mk:
            return False
        now_t = float(observed_at if observed_at is not None else time.time())
        with self._lock, self._connect() as c:
            self._ensure_row(c, ak, mk, str(model or ''), now_t)
            c.execute(
                'UPDATE observed_context_windows '
                'SET probed_window=?, probed_detail=?, probed_updated_at=?, raw_model=?, updated_at=? '
                'WHERE agent_key=? AND model_key=?',
                (val, str(detail or '')[:160], now_t, str(model or '')[:160], now_t, ak, mk),
            )
            return True

    def set_user_override(
        self,
        agent: str | None,
        model: str | None,
        window_tokens: int | None,
        *,
        note: str = '',
    ) -> dict[str, Any]:
        ak, mk = self._primary_key(agent, model)
        if not ak or not mk:
            raise ValueError('agent 与 model 不能为空')
        now_t = time.time()
        if window_tokens is None:
            with self._lock, self._connect() as c:
                c.execute(
                    'UPDATE observed_context_windows '
                    'SET override_window=NULL, override_note="", override_updated_at=NULL, updated_at=? '
                    'WHERE agent_key=? AND model_key=?',
                    (now_t, ak, mk),
                )
            return self.get_record(ak, model)
        val = _safe_window_int(window_tokens)
        if val is None:
            raise ValueError(f'上下文容量必须是 {MIN_VALID_WINDOW:,} 到 {MAX_VALID_WINDOW:,} 之间的整数')
        clean_note = ' '.join(str(note or '').split())[:120]
        with self._lock, self._connect() as c:
            self._ensure_row(c, ak, mk, str(model or ''), now_t)
            c.execute(
                'UPDATE observed_context_windows '
                'SET override_window=?, override_note=?, override_updated_at=?, raw_model=?, updated_at=? '
                'WHERE agent_key=? AND model_key=?',
                (val, clean_note, now_t, str(model or '')[:160], now_t, ak, mk),
            )
        return self.get_record(ak, model)

    def get_record(self, agent: str | None, model: str | None) -> dict[str, Any]:
        ak = normalize_agent_key(agent)
        keys = model_lookup_keys(ak, model)
        if not ak or not keys:
            return {}
        with self._lock, self._connect() as c:
            for mk in keys:
                row = c.execute(
                    'SELECT agent_key, model_key, raw_model, compact_window, compact_samples, compact_updated_at, '
                    'error_window, error_updated_at, probed_window, probed_detail, probed_updated_at, '
                    'override_window, override_note, override_updated_at, peak_input_tokens, peak_updated_at, updated_at '
                    'FROM observed_context_windows WHERE agent_key=? AND model_key=?',
                    (ak, mk),
                ).fetchone()
                if row:
                    return {
                        'agent': row[0],
                        'modelKey': row[1],
                        'rawModel': row[2],
                        'compactWindow': row[3],
                        'compactSamples': int(row[4] or 0),
                        'compactUpdatedAt': row[5],
                        'errorWindow': row[6],
                        'errorUpdatedAt': row[7],
                        'probedWindow': row[8],
                        'probedDetail': row[9] or '',
                        'probedUpdatedAt': row[10],
                        'overrideWindow': row[11],
                        'overrideNote': row[12] or '',
                        'overrideUpdatedAt': row[13],
                        'peakInputTokens': int(row[14] or 0),
                        'peakUpdatedAt': row[15],
                        'updatedAt': row[16],
                    }
        return {}

    def record_endpoint_models(self, endpoint_url: str | None, model_metadata: dict[str, dict[str, Any]] | None) -> int:
        host = endpoint_host_key(endpoint_url)
        if not host or not isinstance(model_metadata, dict):
            return 0
        now_t = time.time()
        saved = 0
        with self._lock, self._connect() as c:
            for mid, meta in model_metadata.items():
                if not isinstance(meta, dict):
                    continue
                ctx = _safe_window_int(meta.get('contextWindow') or meta.get('context_length') or meta.get('inputTokenLimit'))
                out = _safe_window_int(meta.get('maxOutputTokens') or meta.get('max_output_tokens'), minimum=64)
                if ctx is None and out is None:
                    continue
                keys = model_lookup_keys('', mid)
                for mk in keys[:2]:
                    c.execute(
                        'INSERT OR REPLACE INTO endpoint_model_catalog '
                        '(endpoint_host, model_key, raw_model, context_window, max_output_tokens, updated_at) '
                        'VALUES (?, ?, ?, ?, ?, ?)',
                        (host, mk, str(mid)[:160], ctx, out, now_t),
                    )
                saved += 1
        return saved

    def lookup_endpoint_window(self, model: str | None, endpoint_url: str | None = None) -> tuple[int | None, str]:
        keys = model_lookup_keys('', model)
        if not keys:
            return None, ''
        host = endpoint_host_key(endpoint_url)
        with self._lock, self._connect() as c:
            if host:
                for mk in keys:
                    row = c.execute(
                        'SELECT context_window FROM endpoint_model_catalog '
                        'WHERE endpoint_host=? AND model_key=? AND context_window IS NOT NULL',
                        (host, mk),
                    ).fetchone()
                    if row and row[0]:
                        return int(row[0]), host
                return None, ''
            # Without a known endpoint host, only return an unambiguous value agreed on by recorded endpoints.
            vals: list[tuple[int, str]] = []
            for mk in keys:
                rows = c.execute(
                    'SELECT context_window, endpoint_host FROM endpoint_model_catalog '
                    'WHERE model_key=? AND context_window IS NOT NULL',
                    (mk,),
                ).fetchall()
                if rows:
                    vals = [(int(r[0]), str(r[1])) for r in rows if r[0]]
                    break
            distinct = {v for v, _ in vals}
            if len(distinct) == 1:
                return vals[0][0], vals[0][1]
        return None, ''

    def resolve_stored(
        self,
        agent: str | None,
        model: str | None,
        *,
        endpoint_url: str | None = None,
        current_input: int = 0,
    ) -> tuple[int | None, str, dict[str, Any]]:
        """Return the highest-rank stored context window and full observation metadata."""
        rec = self.get_record(agent, model)
        ep_win, ep_host = self.lookup_endpoint_window(model, endpoint_url)
        peak = max(int(rec.get('peakInputTokens') or 0), int(current_input or 0))
        compact_w = rec.get('compactWindow')
        if isinstance(compact_w, int) and compact_w > 0 and peak > int(compact_w * 1.15):
            compact_w = None

        meta = {
            'peakInputTokens': peak,
            'compactWindow': compact_w,
            'compactSamples': int(rec.get('compactSamples') or 0),
            'errorWindow': rec.get('errorWindow'),
            'probedWindow': rec.get('probedWindow'),
            'probedDetail': rec.get('probedDetail') or '',
            'overrideWindow': rec.get('overrideWindow'),
            'overrideNote': rec.get('overrideNote') or '',
            'endpointWindow': ep_win,
            'endpointHost': ep_host,
        }

        candidates: list[tuple[int, int, str]] = []
        if rec.get('probedWindow'):
            candidates.append((SOURCE_RANK['probed'], int(rec['probedWindow']), 'probed'))
        if rec.get('errorWindow'):
            candidates.append((SOURCE_RANK['error_limit'], int(rec['errorWindow']), 'error_limit'))
        if rec.get('overrideWindow'):
            candidates.append((SOURCE_RANK['user_override'], int(rec['overrideWindow']), 'user_override'))
        if ep_win:
            candidates.append((SOURCE_RANK['endpoint'], int(ep_win), 'endpoint'))
        if compact_w:
            candidates.append((SOURCE_RANK['compaction'], int(compact_w), 'compaction'))

        if not candidates:
            return None, 'unknown', meta
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, best_win, best_src = candidates[0]
        return best_win, best_src, meta
