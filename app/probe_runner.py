"""L1 manual active micro-probe engine for AgentBench (HTTP API + Local CLI).

Pure Python standard library (urllib.request + subprocess), zero new deps.
STRICT SAFETY CONTRACT:
- Never auto-runs in background; invoked strictly on explicit user request.
- API keys live only in memory for the single probe execution and are NEVER
  written to disk, logged, or echoed back in results.
- In offline Demo / Smoke / Capture mode (allow_network=False), external HTTP
  and real CLI invocations are blocked unless targeting a local loopback mock
  server in unit tests; synthetic deterministic fixtures are returned instead.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import as_completed
import fingerprint_budget as FB
from fingerprint_evidence import is_loopback_url as _is_loopback_url
from fingerprint_budget import Pool as ThreadPoolExecutor
import itertools
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import bench_tasks as BT
import tls_http as TLS
from typing import Any, Callable


def _token_count(value: Any) -> int | None:
    """Return validated non-negative JS-safe integer token count, or None."""
    if type(value) is int and 0 <= value < 2**53:
        return value
    return None


def _meter_usage(usage: dict[str, Any], protocol: str) -> tuple[int | None, int | None, int | None]:
    """Return inclusive input, cache read, and cache creation token counts."""
    if protocol == 'gemini':
        total = _token_count(usage.get('promptTokenCount'))
        read = _token_count(usage.get('cachedContentTokenCount'))
        return total, read, None
    if protocol == 'anthropic':
        raw = _token_count(usage.get('input_tokens'))
        read = _token_count(usage.get('cache_read_input_tokens'))
        write = _token_count(usage.get('cache_creation_input_tokens'))
        total = None if raw is None else raw + (read or 0) + (write or 0)
        return total, read, write
    native = protocol == 'responses'
    total = _token_count(usage.get('input_tokens') if native else usage.get('prompt_tokens', usage.get('input_tokens')))
    keys = ('input_tokens_details', 'prompt_tokens_details') if native else ('prompt_tokens_details', 'input_tokens_details')
    write = next((_token_count(usage[key]['cache_write_tokens']) for key in keys
                  if isinstance(usage.get(key), dict) and 'cache_write_tokens' in usage[key]), None)
    for key in keys:
        details = usage.get(key)
        if isinstance(details, dict) and 'cached_tokens' in details:
            return total, _token_count(details['cached_tokens']), write
    for key in ('prompt_cache_hit_tokens', 'cache_read_input_tokens', 'cached_tokens'):
        if key in usage:
            return total, _token_count(usage[key]), write
    return total, None, write


def _modality_tokens(usage: dict[str, Any], protocol: str) -> dict[str, int]:
    """Extract per-modality input token counts when reported by provider."""
    out: dict[str, int] = {}
    if not isinstance(usage, dict):
        return out
    if protocol == 'gemini':
        details = usage.get('promptTokensDetails')
        if isinstance(details, list):
            for entry in details:
                if not isinstance(entry, dict):
                    continue
                mod = str(entry.get('modality') or '').strip().lower()
                cnt = _token_count(entry.get('tokenCount'))
                if mod and cnt is not None:
                    out[mod] = out.get(mod, 0) + cnt
        return out
    for key in ('input_tokens_details', 'prompt_tokens_details'):
        details = usage.get(key)
        if isinstance(details, dict):
            for field, mod in (('audio_tokens', 'audio'), ('image_tokens', 'image'), ('video_tokens', 'video'), ('text_tokens', 'text')):
                cnt = _token_count(details.get(field))
                if cnt is not None:
                    out[mod] = cnt
    return out

CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

# Fixed multilingual pangram / structural probes for MeterPrint-style prompt token footprints
TOKENIZER_PROBES = (
    ('en', 'The quick brown fox jumps over 13 lazy dogs while parsing UTF-8 JSON payloads cleanly.'),
    ('zh', '敏捷的棕色狐狸跳过十三只懒狗，同时准确解析包含中文与数字的 JSON 协议载荷。'),
    ('mix', '{"id":"fp_9201","lang":["en","zh","ja"],"expr":"(a+b)*c == 42","note":"分词器边界检测"}'),
)

SINGLE_TOKEN_PROMPTS = (
    ('en_num', 'Reply with ONLY one integer between 1 and 20, nothing else.'),
    ('zh_num', '只回复一个 1 到 20 之间的整数，不要输出任何其他字符。'),
    ('en_word', 'Reply with ONLY one common English noun (one word), nothing else.'),
)

ALLOWED_CLI_AGENTS = ('codex', 'claude', 'dsh', 'opencode', 'qoder', 'ollama', 'pi', 'codebuddy')


def allowed_cli_agents():
    """Built-in CLI probe agents plus any discovered local CLI agents."""
    items = list(ALLOWED_CLI_AGENTS)
    seen = set(items)
    try:
        import agent_registry as _AR
        for key, spec in _AR.get_discovered().items():
            if spec.has_cli and key not in seen:
                items.append(key)
                seen.add(key)
    except Exception:
        pass
    return tuple(items)


def jensen_shannon_divergence(
    dist_p: dict[str, float],
    dist_q: dict[str, float],
    *,
    smoothing: float = 0.0,
) -> float:
    """Compute base-2 Jensen-Shannon divergence in [0.0, 1.0]."""
    if not dist_p or not dist_q:
        return 0.0
    keys = sorted(set(dist_p) | set(dist_q))
    alpha = max(0.0, float(smoothing))
    sum_p = sum(max(0.0, float(dist_p.get(k, 0.0))) + alpha for k in keys)
    sum_q = sum(max(0.0, float(dist_q.get(k, 0.0))) + alpha for k in keys)
    if sum_p <= 0 or sum_q <= 0:
        return 0.0
    p = {k: (max(0.0, float(dist_p.get(k, 0.0))) + alpha) / sum_p for k in keys}
    q = {k: (max(0.0, float(dist_q.get(k, 0.0))) + alpha) / sum_q for k in keys}
    m = {k: 0.5 * (p[k] + q[k]) for k in keys}

    def kl(a: dict[str, float], b: dict[str, float]) -> float:
        total = 0.0
        for k in keys:
            ak = a[k]
            bk = b[k]
            if ak > 0 and bk > 0:
                total += ak * math.log2(ak / bk)
        return total

    jsd = 0.5 * kl(p, m) + 0.5 * kl(q, m)
    return round(max(0.0, min(1.0, jsd)), 4)


def distribution_test(current, reference):
    """Exact conditional null for mean per-prompt JSD, ≤6+6 observations per prompt.

    Enumerate allocations within each prompt and convolve the three discrete
    null distributions. Distances are integer units of the displayed precision.
    """
    def split(counts, tag):
        result = []
        for key, n in counts.items():
            if key.startswith(tag + ':'):
                if type(n) is not int or not 1 <= n <= 6 or key.endswith(':<empty>'):
                    return []
                result.extend([key] * n)
        return result

    def distance(a, b):
        return round(jensen_shannon_divergence(Counter(a), Counter(b)) * 10000)

    observed = 0
    null = Counter({0: 1})
    for tag, _ in SINGLE_TOKEN_PROMPTS:
        a, b = split(current, tag), split(reference, tag)
        if not (len(a) == len(b) and len(a) in (4, 6)):
            return None
        observed += distance(a, b)
        pooled = a + b
        hist = Counter()
        for indices in itertools.combinations(range(len(pooled)), len(a)):
            hist[distance([pooled[i] for i in indices],
                          [x for i, x in enumerate(pooled) if i not in indices])] += 1
        combined = Counter()
        for d, n in null.items():
            for x, m in hist.items():
                combined[d+x] += n*m
        null = combined
    total = sum(null.values())
    return dict(jsd=round(observed / (10000 * len(SINGLE_TOKEN_PROMPTS)), 4),
                p=sum(n for d, n in null.items() if d >= observed) / total, allocations=total)


def _redact(text: str, secret: str = '') -> str:
    out = str(text or '')
    if secret and len(secret) >= 4:
        out = out.replace(secret, '***REDACTED***')
    out = re.sub(r'(sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{20,}|Bearer\s+[A-Za-z0-9._-]{8,})', '***REDACTED***', out)
    out = re.sub(r'([?&]key=)[^&\s"\']+', r'\1***REDACTED***', out, flags=re.IGNORECASE)
    return out[:280]


def _is_opencode_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(str(url or '').strip()).hostname or '').lower()
        return host == 'opencode.ai' or host.endswith('.opencode.ai')
    except ValueError:
        return False


def _new_opencode_session_id() -> str:
    return f'ses_ab_{uuid.uuid4().hex[:16]}'


def _validate_http_url(url: str, *, protocol: str = '', model: str = '') -> str:
    clean = str(url or '').strip()
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('请输入有效的 http:// 或 https:// 端点地址')
    if not parsed.hostname or parsed.port == 0 or parsed.netloc.endswith(':') or any(c.isspace() for c in parsed.netloc):
        raise ValueError('地址或端口无效（端口范围 1–65535）')
    if parsed.username is not None or parsed.password is not None:
        raise ValueError('地址中不能包含凭据')
    # Collapse only repeated identical API-version segments, never a gateway prefix.
    path = re.sub(r'(/v1(?:beta)?)(?:\1)+(?=/|$)', r'\1', parsed.path)
    if path != parsed.path:
        parsed = parsed._replace(path=path)
        clean = parsed.geturl()
    proto = str(protocol or '').strip().lower()
    if proto == 'gemini':
        # Never embed API keys in Gemini URL queries; always strip query and pass x-goog-api-key header.
        path = parsed.path.rstrip('/')
        low = path.lower()
        if low.endswith(':streamgeneratecontent'):
            path = path[:-len(':streamgeneratecontent')] + ':generateContent'
            return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, '', '', ''))
        if low.endswith(':generatecontent'):
            return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, '', '', ''))
        for suffix in ('/chat/completions', '/completions', '/responses', '/messages'):
            if low.endswith(suffix):
                path = path[:-len(suffix)]
                low = path.lower()
                break
        if not path:
            path = '/v1beta'
        elif low == '/v1':
            path = '/v1beta'
        clean_model = str(model or '').strip()
        if clean_model.startswith('models/'):
            clean_model = clean_model[len('models/'):]
        if clean_model:
            safe_model = urllib.parse.quote(clean_model, safe='-_.')
            if path.lower().endswith('/models'):
                path = f'{path}/{safe_model}:generateContent'
            else:
                path = f'{path}/models/{safe_model}:generateContent'
        return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, '', '', ''))
    if proto == 'responses':
        path = parsed.path.rstrip('/')
        for suffix in ('/chat/completions', '/completions', '/messages'):
            if path.lower().endswith(suffix):
                path = path[:-len(suffix)]
                break
        if not path.lower().endswith('/responses'):
            path = (path or '/v1') + '/responses'
        return parsed._replace(path=path, fragment='').geturl()
    if proto in ('openai', 'anthropic'):
        path = parsed.path.rstrip('/')
        low = path.lower()
        if proto == 'anthropic':
            if not low.endswith('/messages'):
                if not path:
                    path = '/v1/messages'
                elif re.search(r'/v\d+(?:alpha\d*|beta\d*)?$', low):
                    path = f'{path}/messages'
        else:
            if not low.endswith(('/chat/completions', '/completions', '/responses')):
                if not path:
                    path = '/v1/chat/completions'
                elif re.search(r'/v\d+(?:alpha\d*|beta\d*)?$', low) or low.endswith('/openai'):
                    path = f'{path}/chat/completions'
        if path != parsed.path:
            clean = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, parsed.query, ''))
    return clean


def _resolve_models_url(url: str, *, protocol: str = 'openai') -> str:
    """Derive the GET /v1/models (or /v1beta/models for Gemini) endpoint."""
    proto = str(protocol or 'openai').strip().lower()
    clean = _validate_http_url(url)
    parsed = urllib.parse.urlparse(clean)
    path = parsed.path.rstrip('/')
    low = path.lower()
    if proto == 'gemini':
        idx = low.find('/models/')
        if idx >= 0:
            path = path[:idx] + '/models'
        elif not low.endswith('/models'):
            if not path or low == '/v1':
                path = '/v1beta/models'
            else:
                path = f'{path}/models'
        return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, '', '', ''))
    for suffix in ('/chat/completions', '/completions', '/responses', '/messages'):
        if low.endswith(suffix):
            path = path[: len(path) - len(suffix)]
            low = path.lower()
            break
    if not low.endswith('/models'):
        if not path:
            path = '/v1/models'
        else:
            path = f'{path}/models'
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, '', '', ''))


def _resolve_files_url(url: str) -> str:
    """Derive the OpenAI /v1/files endpoint from a Base, chat/completions, or responses URL."""
    clean = _validate_http_url(url)
    parsed = urllib.parse.urlparse(clean)
    path = parsed.path.rstrip('/')
    low = path.lower()
    for suffix in ('/chat/completions', '/completions', '/responses', '/messages', '/models'):
        if low.endswith(suffix):
            path = path[: len(path) - len(suffix)]
            low = path.lower()
            break
    if not low.endswith('/files'):
        path = '/v1/files' if not path else f'{path}/files'
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, '', '', ''))


class _CurlHttpStatusError(RuntimeError):
    """HTTP error status observed via curl fallback."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _curl_get_text(
    url: str,
    headers: dict[str, str],
    *,
    timeout: float = 15.0,
    api_key: str = '',
) -> str:
    """Fallback GET using system curl when stdlib urllib hits IncompleteRead."""
    curl_exe = shutil.which('curl')
    if not curl_exe:
        raise RuntimeError('curl unavailable')

    def _esc(val: str) -> str:
        clean = str(val).replace('\r', '').replace('\n', '')
        return clean.replace('\\', '\\\\').replace('"', '\\"')

    marker = '__AGENTBENCH_HTTP_CODE__:'
    cfg_lines = [
        f'url = "{_esc(url)}"',
        'silent',
        'show-error',
        f'max-time = {max(1, int(math.ceil(timeout)))}',
        f'write-out = "\\n{marker}%{{http_code}}"',
    ]
    for k, v in headers.items():
        cfg_lines.append(f'header = "{_esc(k)}: {_esc(v)}"')
    cfg_payload = ('\n'.join(cfg_lines) + '\n').encode('utf-8')

    proc = subprocess.run(
        [curl_exe, '-q', '--http1.1', '-K', '-'],
        input=cfg_payload,
        capture_output=True,
        timeout=max(5.0, float(timeout) + 5.0),
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        err_msg = proc.stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(_redact(err_msg or f'curl exit {proc.returncode}', api_key))

    out = proc.stdout.decode('utf-8', errors='replace')
    needle = f'\n{marker}'
    idx = out.rfind(needle)
    if idx < 0 and out.startswith(marker):
        body = ''
        code_raw = out[len(marker):].strip()
    elif idx >= 0:
        body = out[:idx]
        code_raw = out[idx + len(needle):].strip()
    else:
        return out

    code = int(code_raw) if code_raw.isdigit() else 0
    if code >= 400:
        raise _CurlHttpStatusError(code, f'HTTP {code}: {_redact(body.strip(), api_key)}')
    if code == 0:
        raise RuntimeError('curl returned invalid HTTP status')
    return body


def _provider_request(url, headers, **options):
    # Credentials only go to the requested host. Do not copy them onto redirects.
    auth = {'x-api-key', 'authorization', 'x-goog-api-key'}
    req = urllib.request.Request(url, headers={k:v for k,v in headers.items() if k.lower() not in auth}, **options)
    for k,v in headers.items():
        if k.lower() in auth:
            req.add_unredirected_header(k,v)
    return req


def upload_temp_file(
    *,
    endpoint: str,
    api_key: str,
    filename: str,
    data: bytes,
    mime_type: str = 'application/octet-stream',
    purpose: str = 'user_data',
    timeout: float = 25.0,
) -> str:
    """Upload a temporary micro-media file to POST /v1/files (only on explicit user opt-in)."""
    files_url = _resolve_files_url(endpoint)
    boundary = f'----AgentBenchBoundary{uuid.uuid4().hex}'
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\n{purpose}\r\n'.encode('utf-8'),
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f'Content-Type: {mime_type}\r\n\r\n'
        ).encode('utf-8')
        + data
        + b'\r\n',
        f'--{boundary}--\r\n'.encode('utf-8'),
    ]
    body = b''.join(parts)
    headers = {
        'Content-Type': f'multipart/form-data; boundary={boundary}',
        'User-Agent': 'AgentBench-Probe/1.0',
    }
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    req = _provider_request(files_url, headers, data=body, method='POST')
    try:
        with TLS.urlopen_secure(req, timeout=timeout, urlopen_fn=urllib.request.urlopen, single_attempt=True) as resp:
            raw = _response_bytes(resp, time.monotonic() + timeout)
    except TLS.TlsCertificateError as exc:
        raise ProbeTlsError(_redact(str(exc), api_key)) from None
    except urllib.error.HTTPError as exc:
        err_body = ''
        try:
            err_body = exc.read(1024).decode('utf-8', errors='replace')
        except Exception:
            pass
        raise ProbeHttpError(f'HTTP {exc.code}: {_redact(err_body or exc.reason, api_key)}', status_code=exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        if TLS.is_tls_cert_error(exc):
            raise ProbeTlsError(_redact(TLS.format_tls_error(exc), api_key)) from None
        raise ProbeTransportError(_redact(str(exc), api_key)) from None
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise ProbeProtocolError('Files API 返回非 JSON 载荷') from None
    file_id = parsed.get('id') if isinstance(parsed, dict) else None
    if not isinstance(file_id,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,255}',file_id):
        raise ProbeProtocolError('Files API 未返回有效 file_id')
    return file_id


def delete_temp_file(
    *,
    endpoint: str,
    api_key: str,
    file_id: str,
    timeout: float = 15.0,
) -> bool:
    """Delete a temporary file previously uploaded via upload_temp_file."""
    fid = file_id
    if not isinstance(fid,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,255}',fid):
        return False
    files_url = _resolve_files_url(endpoint).rstrip('/') + '/' + urllib.parse.quote(fid, safe='')
    headers = {'User-Agent': 'AgentBench-Probe/1.0'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    req = _provider_request(files_url, headers, method='DELETE')
    try:
        with TLS.urlopen_secure(req, timeout=timeout, urlopen_fn=urllib.request.urlopen, single_attempt=True) as resp:
            status=getattr(resp,'status',None)
            if status==204:
                return True
            if status!=200:
                return False
            receipt=json.loads(resp.read(8192))
            return isinstance(receipt,dict) and receipt.get('deleted') is True and receipt.get('id')==fid
    except Exception:
        return False


def fetch_endpoint_models(
    *,
    protocol: str = 'openai',
    endpoint: str = '',
    api_key: str = '',
    allow_network: bool = False,
    timeout: float = 4.0,
    single_attempt: bool = False,
) -> dict[str, Any]:
    """Fetch available model IDs via GET /v1/models (or /v1beta/models for Gemini)."""
    proto = str(protocol or 'openai').strip().lower()
    if proto not in ('openai', 'anthropic', 'gemini', 'responses'):
        proto = 'openai'
    is_loopback = _is_loopback_url(endpoint)
    if not allow_network and not is_loopback:
        demo_default = 'https://generativelanguage.googleapis.com/v1beta' if proto == 'gemini' else 'https://api.deepseek.com/v1'
        demo_url = _resolve_models_url(endpoint or demo_default, protocol=proto) if endpoint else _resolve_models_url(demo_default, protocol=proto)
        return {
            'models': [
                'deepseek-v4.1-flash-1214',
                'deepseek-v4.1-flash-1017',
                'deepseek-flash',
                'gpt-6.3-astra',
                'gemini-4-neon',
                'anthropic/claude-opus-4.6',
                'qwen/qwen3.5-35b-a3b',
            ],
            'modelMetadata': {},
            'modelsUrl': demo_url,
            'count': 7,
            'simulated': True,
        }

    models_url = _resolve_models_url(endpoint, protocol=proto)
    headers = {'Accept': 'application/json', 'User-Agent': 'AgentBench-Probe/1.0'}
    if proto == 'anthropic':
        if api_key:
            headers['x-api-key'] = api_key
        headers['anthropic-version'] = '2023-06-01'
    elif proto == 'gemini':
        if api_key:
            headers['x-goog-api-key'] = api_key
    else:
        if api_key:
            headers['Authorization'] = f'Bearer {api_key}'

    raw = ''
    deadline = time.monotonic() + (timeout if single_attempt else 2*timeout + 0.5)
    attempts=0
    for attempt in range(1 if single_attempt else 2):
        attempts+=1
        req = _provider_request(models_url, headers, method='GET')
        try:
            with TLS.urlopen_secure(req, timeout=timeout, urlopen_fn=urllib.request.urlopen,
                                    single_attempt=single_attempt) as resp:
                raw = _response_bytes(resp, deadline)
                break
        except TLS.TlsCertificateError as exc:
            raise ProbeTlsError(_redact(str(exc), api_key)) from None
        except urllib.error.HTTPError as exc:
            err_body = ''
            try:
                if 'json' in str(exc.headers.get('Content-Type','')).lower():
                    err_body = exc.read(1024).decode('utf-8', errors='replace')
            except Exception:
                pass
            if (not single_attempt and attempt == 0 and exc.code in (502, 503, 504)
                    and not (exc.headers and exc.headers.get('Retry-After'))):
                time.sleep(0.5)
                continue
            raise ProbeHttpError(f'HTTP {exc.code}: {_redact(err_body or exc.reason, api_key)}', status_code=exc.code) from None
        except http.client.IncompleteRead as exc:
            if single_attempt:
                raise ProbeProtocolError('目录响应不完整，未自动重试') from None
            try:
                attempts+=1
                raw = _curl_get_text(models_url, headers, timeout=timeout, api_key=api_key)
                break
            except _CurlHttpStatusError as http_exc:
                raise ProbeHttpError(str(http_exc), status_code=http_exc.code) from None
            except Exception:
                if attempt == 0:
                    time.sleep(0.5)
                    continue
                raise RuntimeError(f'拉取模型列表失败：{_redact(str(exc), api_key)}') from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            if TLS.is_tls_cert_error(exc):
                raise ProbeTlsError(_redact(TLS.format_tls_error(exc), api_key)) from None
            if not single_attempt and attempt == 0:
                time.sleep(0.5)
                continue
            if isinstance(exc, TimeoutError) or isinstance(getattr(exc, 'reason', None), TimeoutError):
                raise RuntimeError('拉取模型列表超时，请检查地址后重试') from None
            raise RuntimeError(f'拉取模型列表失败：{_redact(str(exc), api_key)}') from None

    stripped_raw = str(raw or '').lstrip()
    if stripped_raw.lower().startswith(('<!doctype', '<html')):
        raise ProbeProtocolError('模型列表接口返回 HTML 页面而非 JSON 载荷') from None
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise ProbeProtocolError('模型列表接口返回非 JSON 载荷') from None

    items = parsed
    if isinstance(parsed, dict):
        if parsed.get('error') or parsed.get('success') is False:
            raise ProbeProtocolError('模型列表返回错误对象，不能认定渠道或型号可用')
        items = parsed.get('data', parsed.get('models'))
    if not isinstance(items, list):
        raise ProbeProtocolError('未找到有效的模型列表，可手动输入完整型号')

    seen: set[str] = set()
    models: list[str] = []
    model_metadata: dict[str, dict[str, Any]] = {}
    for item in items:
        mid = ''
        if isinstance(item, str):
            mid = item.strip()
        elif isinstance(item, dict):
            value = item.get('id') or item.get('name') or item.get('model')
            mid = value.strip() if isinstance(value, str) else ''
        if proto == 'gemini' and mid.startswith('models/'):
            mid = mid[len('models/'):]
        if mid and mid not in seen:
            seen.add(mid)
            models.append(mid)
            if isinstance(item, dict):
                extracted = _extract_endpoint_model_metadata(item, proto)
                if extracted:
                    model_metadata[mid] = extracted
    if items and not models:
        raise ProbeProtocolError('模型列表未包含有效的型号 ID')
    models.sort(key=lambda s: s.lower())
    return {
        'models': models,
        'modelMetadata': model_metadata,
        'modelsUrl': models_url,
        'attempts':attempts,'inference':0,
        'count': len(models),
        'simulated': False,
    }


def _extract_endpoint_model_metadata(item: dict[str, Any], proto: str) -> dict[str, Any]:
    """Extract strictly typed, sanitized capability & limit metadata from a /models entry."""
    meta: dict[str, Any] = {}
    lim = item.get('limit') if isinstance(item.get('limit'), dict) else {}
    top_prov = item.get('top_provider') if isinstance(item.get('top_provider'), dict) else {}

    for raw_ctx in (
        item.get('inputTokenLimit'),
        item.get('context_length'),
        item.get('max_context_length'),
        item.get('max_model_len'),
        item.get('context_window'),
        item.get('contextWindow'),
        item.get('max_input_tokens'),
        lim.get('context'),
        top_prov.get('context_length'),
    ):
        cnt = _token_count(raw_ctx)
        if cnt is not None and cnt >= 1024:
            meta['contextWindow'] = cnt
            break

    for raw_out in (
        item.get('outputTokenLimit'),
        item.get('max_output_tokens'),
        item.get('max_completion_tokens'),
        item.get('maxOutputTokens'),
        lim.get('output'),
        top_prov.get('max_completion_tokens'),
    ):
        cnt = _token_count(raw_out)
        if cnt is not None and cnt >= 1:
            meta['maxOutputTokens'] = cnt
            break

    allowed_mods = {'text', 'image', 'audio', 'video', 'pdf', 'file'}
    in_mods: list[str] = []

    def _add_mod(val: Any) -> None:
        tok = str(val or '').strip().lower()
        if tok == 'vision':
            tok = 'image'
        if tok in allowed_mods and tok not in in_mods:
            in_mods.append(tok)

    arch = item.get('architecture') if isinstance(item.get('architecture'), dict) else {}
    mods_obj = item.get('modalities') if isinstance(item.get('modalities'), dict) else {}
    for seq in (arch.get('input_modalities'), mods_obj.get('input'), item.get('input_modalities')):
        if isinstance(seq, list):
            for entry in seq:
                _add_mod(entry)

    caps_out: dict[str, bool] = {}
    raw_caps = item.get('capabilities')
    if isinstance(raw_caps, dict):
        for src_k, dst_k in (
            ('vision', 'image'), ('image', 'image'), ('audio', 'audio'),
            ('video', 'video'), ('pdf', 'pdf'),
            ('reasoning', 'reasoning'), ('thinking', 'reasoning'),
            ('tools', 'tools'), ('tool_use', 'tools'), ('function_calling', 'tools'),
            ('structured_output', 'structured_output'),
        ):
            if isinstance(raw_caps.get(src_k), bool):
                caps_out[dst_k] = raw_caps[src_k]
                if raw_caps[src_k] and dst_k in allowed_mods:
                    _add_mod(dst_k)
        cap_in = raw_caps.get('input')
        if isinstance(cap_in, dict):
            for k in ('image', 'audio', 'video', 'pdf', 'text'):
                if isinstance(cap_in.get(k), bool):
                    caps_out[k] = cap_in[k]
                    if cap_in[k]:
                        _add_mod(k)

    sup_params = item.get('supported_parameters')
    if isinstance(sup_params, list):
        p_set = {str(x).strip().lower() for x in sup_params if isinstance(x, str)}
        if 'tools' in p_set or 'tool_choice' in p_set:
            caps_out.setdefault('tools', True)
        if 'reasoning' in p_set or 'include_reasoning' in p_set or 'reasoning_effort' in p_set:
            caps_out.setdefault('reasoning', True)
        if 'structured_outputs' in p_set or 'response_format' in p_set:
            caps_out.setdefault('structured_output', True)

    if in_mods:
        meta['inputModalities'] = in_mods
    if caps_out:
        meta['capabilities'] = caps_out
    if meta:
        meta['source'] = 'endpoint'
    return meta


def _normalize_single_token(text: str) -> str:
    cleaned = re.sub(r'[^0-9A-Za-z\u4e00-\u9fff]+', ' ', str(text or '')).strip().lower()
    if not cleaned:
        return '<empty>'
    return cleaned.split()[0][:24]


_generate_dynamic_tasks = BT.generate


def probe_protocol(protocol, endpoint):
    low_path = urllib.parse.urlparse(str(endpoint or '')).path.rstrip('/').lower()
    if protocol == 'openai' and low_path.endswith('/responses'):
        return 'responses'
    if protocol == 'openai' and ':generatecontent' in low_path:
        return 'gemini'
    if protocol not in ('openai', 'responses', 'anthropic', 'gemini'):
        raise ValueError('未知的探针协议')
    return protocol


def group_name(value, secret):
    label = str(value or '').strip()
    if label and (not re.fullmatch(r'[\w .+\-]{1,32}',label) or 'sk-' in label.lower()
                  or (secret and secret in label)):
        raise ValueError('分组标签请用 1–32 位名称，不要填密钥或链接')
    return label


def probe_target(mode, protocol, cli_agent, model, endpoint, group_label=''):
    protocol = probe_protocol(protocol, endpoint) if mode == 'http' else 'openai'
    name = model.strip() or {'codex': 'gpt-6-luna', 'dsh': 'deepseek-v4.1-flash-1214'}.get(cli_agent, 'claude-sonnet-4.5')
    if mode == 'cli':
        return name, f'cli:{cli_agent}:{name}'
    url = _validate_http_url(endpoint, protocol=protocol) if endpoint else ''
    parts = urllib.parse.urlparse(url)
    # Hash the route, never persist a path containing user secrets.
    route = hashlib.sha256((url + ('\0'+group_label if group_label else '')).encode()).hexdigest()[:20]
    return name, f'http:{protocol}:{parts.hostname or "demo"}:{route}:{name}'


def _extract_last_int(text: str) -> int | None:
    nums = re.findall(r'-?\d+', str(text or ''))
    if not nums:
        return None
    try:
        return int(nums[-1])
    except ValueError:
        return None


def _score_json_task(text: str, expected: dict[str, Any]) -> tuple[bool, str]:
    ok = BT.grade(text, expected)
    return ok, '严格匹配' if ok else '格式或结果不符'


class ProbeTransportError(RuntimeError):
    """Transport failed after potentially sending the body. Do not silently replay."""


class ProbeTlsError(TLS.TlsCertificateError):
    """Strict TLS certificate verification failed."""


class ProbeHttpError(RuntimeError):
    """Upstream returned a non-2xx HTTP status."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail_code = FB.http_detail(status_code, message)


class ProbeProtocolError(RuntimeError):
    """Upstream returned malformed JSON, HTML, error payload, or incomplete stream."""


class ProbeInvalidResponseError(RuntimeError):
    pass


class ProbeEmptyResponse(ProbeInvalidResponseError):
    pass


def _response_bytes(response, deadline):
    """Bound a probe body and recheck the sampling deadline after socket reads."""
    limit = 2 * 1024 * 1024
    chunks = bytearray()
    read_one = getattr(response, 'read1', None)
    if read_one is None:  # small in-memory transports
        chunks.extend(response.read())
    else:
        while len(chunks) <= limit:
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError('采样预算耗尽')
            chunk = read_one(65536)
            if not chunk:
                if getattr(response, 'length', None) and isinstance(response, http.client.HTTPResponse):
                    raise http.client.IncompleteRead(b'', response.length)
                break
            chunks.extend(chunk)
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError('回包超出采样预算')
    if len(chunks) > limit:
        raise RuntimeError('探针回包超出容量限制')
    return chunks.decode('utf-8', errors='replace')


def _parts(value):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise RuntimeError('响应字段结构异常')
    return value


def _encode_content_parts(
    protocol: str,
    content_parts: list[dict[str, Any]],
    *,
    wire_variant: str = 'default',
) -> tuple[list[dict[str, Any]], str]:
    """Translate normalized internal media parts into protocol-native wire parts."""
    wire: list[dict[str, Any]] = []
    tags: list[str] = []
    for part in content_parts:
        ptype = str(part.get('type') or 'text').lower()
        if ptype == 'text':
            txt = str(part.get('text') or '')
            if protocol == 'gemini':
                wire.append({'text': txt})
            elif protocol == 'responses':
                wire.append({'type': 'input_text', 'text': txt})
            else:
                wire.append({'type': 'text', 'text': txt})
            continue
        mime = str(part.get('mime') or 'application/octet-stream')
        b64 = str(part.get('b64') or '')
        file_id = str(part.get('file_id') or '').strip()
        filename = str(part.get('filename') or f'probe.{ptype}')
        if protocol == 'gemini':
            wire.append({'inline_data': {'mime_type': mime, 'data': b64}})
            tags.append(f'gemini:inline_data:{ptype}')
        elif protocol == 'anthropic':
            if ptype == 'image':
                wire.append({'type': 'image', 'source': {'type': 'base64', 'media_type': mime, 'data': b64}})
                tags.append('anthropic:image_b64')
            else:
                wire.append({'type': 'document', 'source': {'type': 'base64', 'media_type': mime, 'data': b64}})
                tags.append(f'anthropic:document_{ptype}')
        elif protocol == 'responses':
            if ptype == 'image':
                wire.append({'type': 'input_image', 'image_url': f'data:{mime};base64,{b64}'})
                tags.append('responses:input_image_b64')
            elif ptype == 'audio':
                if file_id:
                    wire.append({'type': 'input_audio', 'file_id': file_id})
                    tags.append('responses:file_id+input_audio')
                elif wire_variant == 'nested_input_audio':
                    fmt = str(part.get('format') or ('wav' if 'wav' in mime else 'mp3'))
                    wire.append({'type': 'input_audio', 'input_audio': {'data': b64, 'format': fmt}})
                    tags.append('responses:nested_input_audio_b64')
                else:
                    wire.append({'type': 'input_audio', 'audio_url': f'data:{mime};base64,{b64}'})
                    tags.append('responses:input_audio_url_b64')
            elif ptype == 'video':
                if file_id:
                    wire.append({'type': 'input_video_reference', 'execution': 'server', 'file_id': file_id})
                    tags.append('responses:file_id+input_video_reference')
                else:
                    wire.append({'type': 'input_file', 'filename': filename, 'file_data': f'data:{mime};base64,{b64}'})
                    tags.append('responses:input_file_video_b64')
            elif ptype == 'pdf':
                if file_id:
                    wire.append({'type': 'input_file', 'file_id': file_id})
                    tags.append('responses:file_id_pdf')
                else:
                    wire.append({'type': 'input_file', 'filename': filename, 'file_data': f'data:{mime};base64,{b64}'})
                    tags.append('responses:input_file_pdf_b64')
        else:
            # OpenAI Chat Completions & compatible relays
            if ptype == 'image':
                wire.append({'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{b64}'}})
                tags.append('openai:image_url_b64')
            elif ptype == 'audio':
                if wire_variant == 'audio_url':
                    wire.append({'type': 'audio_url', 'audio_url': {'url': f'data:{mime};base64,{b64}'}})
                    tags.append('openai:audio_url_b64')
                else:
                    fmt = str(part.get('format') or ('wav' if 'wav' in mime else 'mp3'))
                    wire.append({'type': 'input_audio', 'input_audio': {'data': b64, 'format': fmt}})
                    tags.append('openai:input_audio')
            elif ptype == 'video':
                wire.append({'type': 'video_url', 'video_url': {'url': f'data:{mime};base64,{b64}'}})
                tags.append('openai:video_url_b64')
            elif ptype == 'pdf':
                wire.append({'type': 'file', 'file': {'filename': filename, 'file_data': f'data:{mime};base64,{b64}'}})
                tags.append('openai:file_data_b64')
    wire_format = '+'.join(dict.fromkeys(tags)) or f'{protocol}:text'
    return wire, wire_format


def _retry_wait(delay, deadline):
    if deadline is not None and time.monotonic() + delay >= deadline:
        raise TimeoutError('剩余时间不足以等待下一次尝试')
    time.sleep(delay)


def _http_call(
    *,
    protocol: str,
    endpoint: str,
    model: str,
    api_key: str,
    prompt: str = '',
    system: str = '',
    max_tokens: int = 64,
    temperature: float | None = 0.0,
    reasoning_effort: str | None = None,
    timeout: float = 25.0,
    deadline: float | None = None,
    replay_transient: bool = True,
    tools: list[dict] | None = None,
    extra_tools: list[dict] | None = None,
    messages: list[dict[str, Any]] | None = None,
    content_parts: list[dict[str, Any]] | None = None,
    wire_variant: str = 'default',
    capture_unrequested_tools: bool = False,
    single_attempt: bool = False,
    session_id: str | None = None,
    d2_arm: str | None = None,
) -> dict[str, Any]:
    """Execute one OpenAI-compatible, Responses, Anthropic Messages, or Gemini Native HTTP call."""
    protocol = probe_protocol(protocol, endpoint)
    url = _validate_http_url(endpoint, protocol=protocol, model=model if protocol == 'gemini' else '')
    headers = {'Content-Type': 'application/json', 'User-Agent': 'AgentBench-Probe/1.0'}
    if _is_opencode_url(url):
        headers['x-opencode-session'] = str(session_id or _new_opencode_session_id())

    wire_format = f'{protocol}:text'
    encoded_parts: list[dict[str, Any]] | None = None
    if content_parts:
        encoded_parts, wire_format = _encode_content_parts(protocol, content_parts, wire_variant=wire_variant)

    if protocol == 'gemini':
        if api_key:
            headers['x-goog-api-key'] = api_key
        contents: list[dict[str, Any]] = []
        if messages:
            for m in messages:
                role = str(m.get('role') or 'user').lower()
                if role == 'system':
                    if not system:
                        system = str(m.get('content') or '')
                    continue
                g_role = 'model' if role in ('assistant', 'model') else 'user'
                c_val = m.get('content')
                if isinstance(c_val, list):
                    p_list, wf = _encode_content_parts('gemini', c_val, wire_variant=wire_variant)
                    wire_format = wf
                    contents.append({'role': g_role, 'parts': p_list})
                else:
                    contents.append({'role': g_role, 'parts': [{'text': str(c_val or '')}]})
        else:
            parts_payload = encoded_parts if encoded_parts is not None else [{'text': prompt}]
            contents.append({'role': 'user', 'parts': parts_payload})
        gen_cfg: dict[str, Any] = {'maxOutputTokens': max(16, int(max_tokens))}
        if temperature is not None:
            gen_cfg['temperature'] = temperature
        if reasoning_effort:
            lvl_map = {'low': 'LOW', 'medium': 'MEDIUM', 'high': 'HIGH', 'max': 'HIGH'}
            gen_cfg['thinkingConfig'] = {'thinkingLevel': lvl_map.get(str(reasoning_effort).lower(), 'MEDIUM')}
        body: dict[str, Any] = {'contents': contents, 'generationConfig': gen_cfg}
        if system:
            body['systemInstruction'] = {'parts': [{'text': system}]}
        if tools:
            body['tools'] = [{
                'functionDeclarations': [
                    {'name': t['name'], 'description': t.get('description', ''), 'parameters': t.get('parameters', {})}
                    for t in tools
                ]
            }]
        if extra_tools:
            body.setdefault('tools', []).extend(extra_tools)
    elif protocol == 'anthropic':
        if api_key:
            headers['x-api-key'] = api_key
        headers['anthropic-version'] = '2023-06-01'
        if messages:
            a_msgs: list[dict[str, Any]] = []
            for m in messages:
                role = str(m.get('role') or 'user').lower()
                if role == 'system':
                    if not system:
                        system = str(m.get('content') or '')
                    continue
                c_val = m.get('content')
                if isinstance(c_val, list):
                    p_list, wf = _encode_content_parts('anthropic', c_val, wire_variant=wire_variant)
                    wire_format = wf
                    a_msgs.append({'role': role, 'content': p_list})
                else:
                    a_msgs.append({'role': role, 'content': str(c_val or '')})
        else:
            user_content: Any = encoded_parts if encoded_parts is not None else prompt
            a_msgs = [{'role': 'user', 'content': user_content}]
        body = {
            'model': model,
            'max_tokens': max_tokens,
            'messages': a_msgs,
        }
        if temperature is not None:
            body['temperature'] = temperature
        if system:
            body['system'] = system
        if reasoning_effort == 'high':
            body['thinking'] = {'type': 'enabled', 'budget_tokens': 1024}
            body['max_tokens'] = max(max_tokens, 2048)
            body.pop('temperature', None)
    else:
        if api_key:
            headers['Authorization'] = f'Bearer {api_key}'
        msgs: list[dict[str, Any]] = []
        if messages:
            if system and not any(str(m.get('role') or '').lower() == 'system' for m in messages):
                msgs.append({'role': 'system', 'content': system})
            for m in messages:
                role = str(m.get('role') or 'user').lower()
                c_val = m.get('content')
                if isinstance(c_val, list):
                    p_list, wf = _encode_content_parts(protocol, c_val, wire_variant=wire_variant)
                    wire_format = wf
                    msgs.append({'role': role, 'content': p_list})
                else:
                    msgs.append({'role': role, 'content': str(c_val or '')})
        else:
            if system:
                msgs.append({'role': 'system', 'content': system})
            user_content = encoded_parts if encoded_parts is not None else prompt
            msgs.append({'role': 'user', 'content': user_content})
        body = {
            'model': model,
            'messages': msgs,
            'max_tokens': max_tokens,
        }
        if protocol == 'responses':
            body = dict(model=model, input=msgs, store=False, max_output_tokens=max(16, max_tokens))
            if reasoning_effort:
                body['reasoning'] = {'effort': reasoning_effort}
            elif temperature is not None:
                body['temperature'] = temperature
        elif reasoning_effort:
            body['reasoning_effort'] = reasoning_effort
        elif temperature is not None:
            body['temperature'] = temperature

    if d2_arm is not None:
        if protocol!='openai' or not single_attempt or system or messages or tools or extra_tools or content_parts:
            raise ValueError('D2 requires isolated OpenAI Chat text turns')
        import deepseek_d2 as D2
        D2.transport(body, d2_arm, urllib.parse.urlsplit(url).hostname)
    if protocol=='openai' and wire_variant=='completion_tokens':
        body['max_completion_tokens']=body.pop('max_tokens')
    if tools and protocol != 'gemini':
        if protocol == 'anthropic':
            body['tools'] = [dict(name=t['name'], description=t['description'], input_schema=t['parameters']) for t in tools]
        elif protocol == 'responses':
            body['tools'] = [dict(type='function', **t) for t in tools]
        else:
            body['tools'] = [dict(type='function', function=t) for t in tools]
    if extra_tools and protocol != 'gemini':
        body.setdefault('tools', []).extend(extra_tools)
        if any(isinstance(t, dict) and t.get('type') == 'video_read' for t in extra_tools):
            wire_format = wire_format + '+video_read'

    data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    raw = ''
    elapsed_ms = 0.0
    resp_headers: dict[str, str] = {}
    http_status = None
    max_attempts = 1 if single_attempt else 3
    compat_adapted = False
    for attempt in range(max_attempts):
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('本轮采样时间已用尽')
            timeout = min(timeout, remaining)
        req = _provider_request(url, headers, data=data, method='POST')
        t0 = time.perf_counter()
        try:
            with TLS.urlopen_secure(req, timeout=timeout, urlopen_fn=urllib.request.urlopen, single_attempt=single_attempt) as resp:
                raw = _response_bytes(resp, deadline)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                http_status = getattr(resp, 'status', None)
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                break
        except TLS.TlsCertificateError as exc:
            raise ProbeTlsError(_redact(str(exc), api_key)) from None
        except urllib.error.HTTPError as exc:
            err_body = ''
            try:
                err_body = exc.read(4096).decode('utf-8', errors='replace')
            except Exception:
                pass
            # Auto-adapt once for OpenAI reasoning models rejecting `max_tokens` or `temperature`
            if exc.code == 400 and protocol not in ('anthropic', 'gemini') and not compat_adapted and attempt < max_attempts - 1:
                low_err = err_body.lower()
                mutated = False
                if 'max_completion_tokens' in low_err and 'max_tokens' in body:
                    body['max_completion_tokens'] = body.pop('max_tokens')
                    mutated = True
                if 'temperature' in low_err and 'temperature' in body:
                    body.pop('temperature', None)
                    mutated = True
                if 'reasoning_effort' in low_err and 'reasoning_effort' in body:
                    body.pop('reasoning_effort', None)
                    mutated = True
                if mutated:
                    compat_adapted = True
                    data = json.dumps(body, ensure_ascii=False).encode('utf-8')
                    continue
            if (replay_transient and exc.code in (502, 503, 504) and attempt < max_attempts - 1
                    and not (exc.headers and exc.headers.get('Retry-After'))):
                _retry_wait(.6 * (attempt + 1), deadline)
                continue
            raise ProbeHttpError(f'HTTP {exc.code}: {_redact(err_body or exc.reason, api_key)}', status_code=exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            if TLS.is_tls_cert_error(exc):
                raise ProbeTlsError(_redact(TLS.format_tls_error(exc), api_key)) from None
            if (deadline is not None and time.monotonic() >= deadline) or isinstance(getattr(exc, 'reason', exc), TimeoutError):
                raise TimeoutError('探针请求超时') from None
            if replay_transient and attempt < max_attempts - 1:
                _retry_wait(.5 * (attempt + 1), deadline)
                continue
            if isinstance(getattr(exc, 'reason', exc), socket.gaierror):
                error = ProbeTransportError('域名解析失败')
                error.detail_code = 'dns'
                raise error from None
            raise ProbeTransportError('网络连接中断') from None

    ctype = str(resp_headers.get('content-type') or '').lower()
    stripped_raw = str(raw or '').lstrip()
    if 'text/html' in ctype or stripped_raw.lower().startswith(('<!doctype', '<html')):
        raise ProbeProtocolError('端点返回 HTML 页面而非 API JSON 响应') from None
    if 'text/event-stream' in ctype or stripped_raw.startswith('data:'):
        raise ProbeProtocolError('端点返回不完整的流式响应，未能解析有效结果') from None
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise ProbeProtocolError('端点返回非 JSON 载荷') from None

    if not isinstance(parsed, dict) or parsed.get('error'):
        err_val = parsed.get('error') if isinstance(parsed, dict) else None
        if isinstance(err_val, dict):
            err_msg = str(err_val.get('message') or err_val.get('code') or '').strip()
        else:
            err_msg = str(err_val or '').strip()
        if err_msg:
            raise ProbeProtocolError(f'服务端返回错误对象：{_redact(err_msg, api_key)}')
        raise ProbeProtocolError('服务端未返回有效推理结果')

    usage = (parsed.get('usageMetadata') if protocol == 'gemini' else parsed.get('usage')) or {}
    if not isinstance(usage, dict):
        usage = {}
    prompt_tokens, cache_read, cache_write = _meter_usage(usage, protocol)
    modality_tokens = _modality_tokens(usage, protocol)
    if protocol == 'gemini':
        limit_field = 'maxOutputTokens'
        output_limit = body['generationConfig']['maxOutputTokens']
        reported_output = _token_count(usage.get('candidatesTokenCount'))
        if reported_output is not None:
            reported_output += _token_count(usage.get('thoughtsTokenCount')) or 0
    else:
        limit_field = next(k for k in ('max_output_tokens', 'max_completion_tokens', 'max_tokens') if k in body)
        output_limit = body[limit_field]
        reported_output = _token_count(usage.get('output_tokens') if protocol != 'openai'
                                       else usage.get('completion_tokens', usage.get('output_tokens')))

    truncated = False
    blocks: list[dict[str, Any]] = []
    msg: dict[str, Any] = {}
    gemini_parts: list[dict[str, Any]] = []
    server_tool_calls: list[dict[str, Any]] = []
    thinking_meta: dict[str, Any] | None = None
    response_model = str(parsed.get('modelVersion') or parsed.get('model') or '')

    if protocol == 'gemini':
        cands = _parts(parsed.get('candidates'))
        if not cands:
            raise ProbeInvalidResponseError('HTTP 200 但 Gemini candidates 为空，未返回有效响应')
        cand0 = cands[0]
        truncated = str(cand0.get('finishReason') or '').upper() == 'MAX_TOKENS'
        content_obj = cand0.get('content') if isinstance(cand0.get('content'), dict) else {}
        gemini_parts = _parts(content_obj.get('parts'))
        text_parts = [str(p.get('text') or '') for p in gemini_parts if not p.get('thought') and isinstance(p.get('text'), str)]
        thought_parts = [str(p.get('text') or '') for p in gemini_parts if p.get('thought') and isinstance(p.get('text'), str)]
        text = '\n'.join(text_parts).strip()
        reasoning_text = '\n'.join(thought_parts).strip()
        reasoning_tokens = _token_count(usage.get('thoughtsTokenCount'))
        completion_tokens = reported_output or 0
    elif protocol == 'responses':
        status = parsed.get('status')
        if status not in (None, 'completed', 'incomplete'):
            raise ProbeProtocolError('Responses 未完成，不能判卷')
        truncated = status == 'incomplete'
        out_items = _parts(parsed.get('output'))
        # Track server-executed built-in tool calls (e.g. video_read_call / video_read)
        for item in out_items:
            itype = str(item.get('type') or '')
            if itype in ('video_read_call', 'video_read') or (itype.endswith('_call') and itype != 'function_call'):
                server_tool_calls.append({'type': itype, 'status': str(item.get('status') or '')})
        # Parse only assistant output_text. Never grade tool calls or summaries.
        parts = [part['text'] for item in out_items
                 if isinstance(item, dict) and item.get('type') == 'message' and item.get('role', 'assistant') == 'assistant'
                 for part in _parts(item.get('content')) if isinstance(part, dict)
                 and part.get('type') == 'output_text' and isinstance(part.get('text'), str)]
        text = '\n'.join(parts).strip()
        if not parsed.get('output') and isinstance(parsed.get('output_text'), str):
            text = parsed['output_text'].strip()
        details = usage.get('output_tokens_details')
        reasoning_tokens = _token_count(details.get('reasoning_tokens')) if isinstance(details, dict) else None
        reasoning_text = ''
        completion_tokens = reported_output or 0
    elif protocol == 'anthropic':
        truncated = parsed.get('stop_reason') == 'max_tokens'
        blocks = _parts(parsed.get('content'))
        if parsed.get('role','assistant')!='assistant' or any(b.get('type')=='text'
                and not isinstance(b.get('text'),str) for b in blocks):
            raise ProbeProtocolError('Messages 回答角色或文本结构不符')
        text_parts = [b['text'] for b in blocks if b.get('type') == 'text']
        thinking_blocks_raw = [b for b in blocks if isinstance(b, dict) and b.get('type') in ('thinking', 'reasoning')]
        if thinking_blocks_raw:
            thinking_meta = {
                'count': len(thinking_blocks_raw),
                'hasSignature': any(bool(b.get('signature')) for b in thinking_blocks_raw),
            }
        thinking_parts = [str(b.get('thinking') or b.get('text') or '') for b in thinking_blocks_raw]
        text = '\n'.join(text_parts).strip()
        if not text and 'content' not in parsed and isinstance(parsed.get('output'), list):
            parts = [part['text'] for item in _parts(parsed.get('output'))
                     if isinstance(item, dict) and item.get('type') == 'message' and item.get('role', 'assistant') == 'assistant'
                     for part in _parts(item.get('content')) if isinstance(part, dict)
                     and part.get('type') == 'output_text' and isinstance(part.get('text'), str)]
            text = '\n'.join(parts).strip()
        reasoning_text = '\n'.join(thinking_parts).strip()
        completion_tokens = reported_output or 0
        reasoning_tokens = _token_count(usage.get('thinking_tokens'))
    else:
        if 'choices' not in parsed and isinstance(parsed.get('output'), list):
            parts = [part['text'] for item in _parts(parsed.get('output'))
                     if isinstance(item, dict) and item.get('type') == 'message' and item.get('role', 'assistant') == 'assistant'
                     for part in _parts(item.get('content')) if isinstance(part, dict)
                     and part.get('type') == 'output_text' and isinstance(part.get('text'), str)]
            text = '\n'.join(parts).strip()
            reasoning_text = ''
            completion_tokens = reported_output or 0
            ct_details = usage.get('completion_tokens_details')
            reasoning_tokens = _token_count(ct_details.get('reasoning_tokens')) if isinstance(ct_details, dict) else None
        else:
            if 'choices' not in parsed or not isinstance(parsed.get('choices'), list):
                raise ProbeProtocolError('响应缺少 choices 列表')
            choices = _parts(parsed.get('choices'))
            if not choices:
                raise ProbeInvalidResponseError('HTTP 200 但 choices 为空，未返回有效响应')
            truncated = bool(isinstance(choices[0], dict) and choices[0].get('finish_reason') == 'length')
            raw_msg = choices[0].get('message') if isinstance(choices[0], dict) else None
            if not isinstance(raw_msg, dict):
                raise ProbeProtocolError('消息结构异常')
            msg = raw_msg
            if msg.get('role','assistant')!='assistant':
                raise ProbeProtocolError('Chat 回答角色不符')
            raw_content = msg.get('content')
            if raw_content is not None and not isinstance(raw_content, (str, list)):
                raise ProbeProtocolError('回答内容结构异常')
            if isinstance(raw_content, list):
                if any(not isinstance(part,dict) or (part.get('type') in (None,'text','output_text')
                       and not isinstance(part.get('text'),str)) for part in raw_content):
                    raise ProbeProtocolError('Chat 文本块结构异常')
                text = '\n'.join(
                    str(part.get('text') or '')
                    for part in raw_content
                    if isinstance(part, dict) and part.get('type') in (None, 'text', 'output_text')
                ).strip()
            else:
                text = str(raw_content or '').strip()
            reasoning_text = str(msg.get('reasoning_content') or msg.get('reasoning') or '').strip()
            completion_tokens = reported_output or 0
            ct_details = usage.get('completion_tokens_details')
            reasoning_tokens = _token_count(ct_details.get('reasoning_tokens')) if isinstance(ct_details, dict) else None

    # Parse function/tool calls (also when capture_unrequested_tools=True for C4 protocol-level proof!)
    calls = []
    if tools or capture_unrequested_tools:
        if protocol == 'gemini':
            candidates = (p.get('functionCall') for p in gemini_parts if isinstance(p, dict) and isinstance(p.get('functionCall'), dict))
        elif protocol == 'responses':
            candidates = (x for x in _parts(parsed.get('output')) if isinstance(x, dict) and x.get('type') == 'function_call')
        elif protocol == 'anthropic':
            candidates = (x for x in blocks if isinstance(x, dict) and x.get('type') == 'tool_use')
        else:
            candidates = (x.get('function') if isinstance(x, dict) else None for x in _parts(msg.get('tool_calls')))
        for call in candidates:
            call = call if isinstance(call, dict) else {}
            if not call.get('name'):
                continue
            args = call.get('args' if protocol == 'gemini' else ('input' if protocol == 'anthropic' else 'arguments'))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = None
            calls.append(dict(name=call.get('name'), args=args))

    finish=''
    refused = False
    pending = False
    if protocol=='gemini':
        finish=str(cand0.get('finishReason') or '').lower()
        refused=finish in ('safety','recitation','blocklist','prohibited_content','spii','image_safety','image_prohibited_content')
        pending=finish=='continuation' or bool(any('functionCall' in p for p in gemini_parts) and not calls)
        if finish not in ('','stop','max_tokens','continuation') and not refused:
            raise ProbeProtocolError('Gemini 未正常生成')
    elif protocol=='responses' or ('output' in parsed and not msg and not blocks):
        finish=str(parsed.get('status') or '')
        items=_parts(parsed.get('output'))
        reason=(parsed.get('incomplete_details') or {})
        refused=(isinstance(reason,dict) and reason.get('reason')=='content_filter') or any(
            x.get('type')=='refusal' for item in items for x in _parts(item.get('content')))
        truncated=not refused and (finish=='incomplete' or any(i.get('status')=='incomplete' for i in items))
        pending=any(i.get('status') in ('in_progress','queued') or (i.get('type')=='function_call' and not calls)
                    for i in items)
        if finish not in ('','completed','incomplete'):
            raise ProbeProtocolError('Responses 未完成，不能判卷')
    elif protocol=='anthropic':
        finish=str(parsed.get('stop_reason') or '')
        refused=finish=='refusal'
        truncated=finish in ('max_tokens','model_context_window_exceeded')
        pending=finish=='pause_turn' or (finish=='tool_use' and not calls)
        if finish not in ('','end_turn','stop_sequence','max_tokens','model_context_window_exceeded','pause_turn','tool_use','refusal'):
            raise ProbeProtocolError('Messages 停止原因未知')
    else:
        finish=str(choices[0].get('finish_reason') or '')
        refused=bool(msg.get('refusal')) or finish=='content_filter'
        pending=bool((finish in ('tool_calls','function_call') or msg.get('tool_calls')) and not calls)
        if finish not in ('','stop','length','content_filter','tool_calls','function_call'):
            raise ProbeProtocolError('Chat 停止原因未知')
    # Only a closed diagnostic enum leaves this adapter, never chain-of-thought.
    cause = None
    if refused:
        cause = 'filtered'
    elif truncated:
        if finish == 'model_context_window_exceeded':
            cause = 'context_window'
        elif finish == 'incomplete' and not (isinstance(reason,dict) and reason.get('reason') == 'max_output_tokens'):
            cause = 'incomplete_unknown'
        elif not text and (reasoning_text or reasoning_tokens):
            cause = 'reasoning_limit'
        else:
            cause = 'output_limit'
    elif not text and not calls and not pending:
        error = ProbeEmptyResponse('HTTP 200 但返回内容为空或仅包含空白字符')
        error.end_cause = 'reasoning_only' if reasoning_text or reasoning_tokens else 'empty_final'
        error.metrics = dict(promptTokens=prompt_tokens, completionTokens=reported_output,
                             cacheReadTokens=cache_read, cacheWriteTokens=cache_write)
        raise error
    elif single_attempt and re.search(r'</?(?:think|thinking|reasoning)>', text, re.I):
        cause = 'unseparated_reasoning'
        text, calls = '', []
    # A provider-issued request identity must be a non-empty scalar ID.
    # Do not silently mint IDs for absent, malformed or intermediate responses.
    wire_id = parsed.get('responseId' if protocol=='gemini' else 'id')
    reply_id = wire_id.strip() if isinstance(wire_id,str) and len(wire_id)<=1024 else ''
    return {
        **({'d2Gaps': D2.likelihoods(parsed)} if d2_arm=='long' else {}),
        'finish':finish, 'truncated':truncated, 'refusal':refused, 'toolPending':pending,
        **({'endCause':cause} if cause else {}),
        **({'failure':'ungradable'} if cause=='unseparated_reasoning' else {}),
        **({'httpStatus':http_status} if type(http_status) is int else {}),
        'terminalUnreported':not bool(finish),
        # A compatible text fallback is displayable, not interchangeable with
        # a response obtained under the declared sampling protocol.
        'protocolMismatch':protocol in ('openai','anthropic') and 'output' in parsed and not msg and not blocks,
        **({'failure':'refusal'} if refused else {'failure':'tool_pending'} if pending else {}),
        **({'toolCalls': calls} if tools else {}),
        **({'unrequestedToolCalls': calls} if (capture_unrequested_tools and not tools and calls) else {}),
        **({'serverToolCalls': server_tool_calls} if server_tool_calls else {}),
        **({'thinkingBlocks': thinking_meta} if thinking_meta else {}),
        **({'modalityTokens': modality_tokens} if modality_tokens else {}),
        'wireFormat': wire_format,
        'text': text,
        'reasoningText': reasoning_text,
        'responseModel': response_model,
        'replyIdDigest': hashlib.sha256(reply_id.encode()).hexdigest() if reply_id else None,
        'systemFingerprint': str(parsed.get('system_fingerprint') or ''),
        'promptTokens': prompt_tokens,
        'promptTokensEstimated': prompt_tokens is None,
        'cacheWriteTokens': cache_write,
        'effortSent': bool(
            body.get('reasoning_effort')
            or body.get('reasoning')
            or (protocol == 'anthropic' and reasoning_effort)
            or (protocol == 'gemini' and reasoning_effort)
        ),
        'limitField': limit_field,
        'outputLimit': output_limit,
        'reportedOutput': reported_output,
        'attempts': attempt + 1,
        'completionTokens': reported_output,
        'cacheReadTokens': cache_read,
        'reasoningTokens': reasoning_tokens,
        'elapsedMs': round(elapsed_ms, 1),
        'codexTurnState': resp_headers.get('x-codex-turn-state', ''),
        'safetyBuffering': resp_headers.get('x-codex-safety-buffering-enabled', ''),
    }


def _resolve_cli_exe(cli_agent: str) -> str | None:
    candidates = {
        'codex': ('codex', 'codex.cmd', 'codex.exe'),
        'claude': ('claude', 'claude.cmd', 'claude.exe'),
        'dsh': ('dsh.cmd', 'dsh.exe', 'dsh'),
        'opencode': ('opencode', 'opencode-cli', 'opencode.exe'),
        'qoder': ('qodercli', 'qodercli.cmd', 'qodercli.exe'),
        'ollama': ('ollama', 'ollama.exe'),
        'pi': ('pi', 'pi.cmd', 'pi.exe'),
        'codebuddy': ('codebuddy', 'codebuddy.cmd', 'codebuddy.exe'),
    }.get(cli_agent, ())
    try:
        import bench_core as _BC
        import agent_registry as _AR
        inst = _AR.get_installation(cli_agent) if hasattr(_AR, 'get_installation') else None
        inv = _BC.resolve_agent_invocation(cli_agent, 'cli', purpose='probe', require_current_validation=True)
        # Authoritative non-fallback boundary: if config is unreadable OR manual lock is active
        # OR discovery is initialized OR sources are disabled, NEVER fall back to legacy PATH / shutil.which!
        if (
            inv.failure_code.startswith('CONFIG_')
            or inv.manual_override
            or inst is not None
            or inv.failure_code == 'DISCOVERY_SOURCE_DISABLED'
        ):
            if inv.failure_code or not inv.target:
                return None
            return str(inv.target)
        if inv.target and not inv.failure_code:
            return str(inv.target)
    except Exception:
        pass
    try:
        import agent_registry as _AR
        spec = _AR.get_spec(cli_agent)
        extra_cmds = list(candidates)
        extra_paths = []
        proc_names = []
        if spec is not None:
            if spec.cli_exe and spec.cli_exe.is_file():
                extra_paths.append(spec.cli_exe)
            for name in spec.commands:
                if name not in extra_cmds:
                    extra_cmds.append(name)
            proc_names.extend(spec.process_names)
        resolved, src = _AR.resolve_cli_executable(
            cli_agent,
            extra_cmds or (cli_agent,),
            candidates=extra_paths,
            process_names=proc_names,
        )
        if src == 'manual_invalid':
            return None
        if resolved is not None:
            return str(resolved)
    except Exception:
        pass
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    return None


class ProbeTimeout(TimeoutError, RuntimeError):
    pass


def _cli_call(
    *,
    cli_agent: str,
    model: str,
    prompt: str,
    timeout: float = 35.0,
    reasoning_effort: str | None = None,
    cancel_event=None,
    on_launch=None,
) -> dict[str, Any]:
    """Execute one controlled single-shot probe via an installed local CLI."""
    if cli_agent not in allowed_cli_agents():
        raise ValueError(f'不支持的本机 CLI：{cli_agent}')
    exe = _resolve_cli_exe(cli_agent)
    if not exe:
        raise RuntimeError(f'本机未找到 {cli_agent} 可执行文件（已检查 PATH）')

    argv_prefix: list[str] = [exe]
    try:
        import bench_core as _BC
        inv = _BC.resolve_agent_invocation(cli_agent, 'cli', purpose='probe', require_current_validation=True)
        if inv.argv_prefix and not inv.failure_code:
            argv_prefix = list(inv.argv_prefix)
        elif exe:
            _e, _pref, _rt, _ok = _BC._build_cli_argv_prefix(Path(exe))
            if _ok and _pref:
                argv_prefix = list(_pref)
    except Exception:
        pass

    spec = None
    try:
        import agent_registry as _AR
        spec = _AR.get_spec(cli_agent)
    except Exception:
        spec = None

    use_stdin = False
    extra_env: dict[str, str] = {}
    if cli_agent == 'claude':
        cmd = [*argv_prefix, '-p', prompt, '--output-format', 'json']
        if model:
            cmd.extend(['--model', model])
    elif cli_agent == 'codex':
        cmd = [
            *argv_prefix, 'exec', '--json', '--ephemeral', '--ignore-user-config',
            '--ignore-rules', '--skip-git-repo-check', '-s', 'read-only',
        ]
        if model:
            cmd.extend(['-m', model])
        if reasoning_effort:
            cmd.extend(['-c', f'model_reasoning_effort="{reasoning_effort}"'])
        cmd.append(prompt)
    elif cli_agent == 'opencode':
        cmd = [*argv_prefix, 'run', '--format', 'json']
        if model:
            cmd.extend(['--model', model])
        cmd.append(prompt)
    elif cli_agent == 'dsh':
        cmd = [*argv_prefix, '--profile', 'headless', '--json', '--approval-policy', 'never', prompt]
    elif cli_agent == 'ollama':
        if not model:
            raise ValueError('Ollama CLI 探针需要指定本地模型名（例如 qwen2.5:7b）')
        cmd = [*argv_prefix, 'run', model, prompt]
    elif spec is not None and (spec.run_args or spec.stdin_prompt):
        use_stdin = bool(spec.stdin_prompt)
        extra_env = dict(spec.extra_env)
        template = list(spec.run_args) if spec.run_args else ([] if use_stdin else ['-p', '{prompt}'])
        cmd = list(argv_prefix)
        for tok in template:
            cmd.append(tok.replace('{prompt}', prompt).replace('{session}', uuid.uuid4().hex[:12]))
        if spec.no_tools_args:
            cmd.extend(spec.no_tools_args)
        if model and not any(flag in cmd for flag in ('-m', '--model')) and spec.key not in ('dsh-tui',):
            cmd.extend(['--model', model])
    else:
        cmd = [*argv_prefix, '-p', prompt]
        if model:
            cmd.extend(['--model', model])

    t0 = time.perf_counter()
    try:
        from fingerprint_cli import run
        proc = run(cmd,prompt if use_stdin else None,timeout,cancel_event,extra_env,on_launch=on_launch)
    except subprocess.TimeoutExpired:
        raise ProbeTimeout(f'{cli_agent} CLI 探针超时（>{int(timeout)}s）') from None
    except OSError as exc:
        raise RuntimeError(f'启动 {cli_agent} CLI 失败：{exc}') from None

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if proc.returncode != 0:
        raise RuntimeError(f'{cli_agent} CLI 返回错误码 {proc.returncode}')

    raw = proc.stdout.strip()
    text = raw
    response_model = ''
    prompt_tokens = 0
    completion_tokens = 0
    cache_read = None
    reasoning_tokens = None

    # Parse JSON / JSONL outputs from claude / codex CLIs when available
    if raw.startswith('{'):
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip().startswith('{')]
        collected_text: list[str] = []
        for ln in lines:
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get('result') and isinstance(obj['result'], str):
                collected_text.append(obj['result'])
            if obj.get('text') and isinstance(obj['text'], str):
                collected_text.append(obj['text'])
            if obj.get('content') and isinstance(obj['content'], str):
                collected_text.append(obj['content'])
            msg_obj = obj.get('message')
            if isinstance(msg_obj, dict):
                if isinstance(msg_obj.get('content'), str) and msg_obj['content'].strip():
                    collected_text.append(msg_obj['content'])
                elif isinstance(msg_obj.get('content'), list):
                    parts = [
                        str(b.get('text') or '')
                        for b in msg_obj['content']
                        if isinstance(b, dict) and b.get('type') in ('text', 'output_text')
                    ]
                    if any(p.strip() for p in parts):
                        collected_text.append('\n'.join(parts))
            item = obj.get('item')
            if isinstance(item, dict) and isinstance(item.get('text'), str):
                collected_text.append(item['text'])
            # OpenCode `run --format json` events: {"type":"text","part":{"type":"text","text":"..."}},
            # {"type":"step_finish","part":{"tokens":{"input":...,"output":...,"reasoning":...,"cache":{"read":...}}}}
            part = obj.get('part')
            if isinstance(part, dict):
                if part.get('type') == 'text' and isinstance(part.get('text'), str) and part['text'].strip():
                    collected_text.append(part['text'])
                if isinstance(part.get('model'), dict) and part['model'].get('id'):
                    response_model = str(part['model']['id'])
                p_toks = part.get('tokens')
                if isinstance(p_toks, dict) and p_toks:
                    p_cache = p_toks.get('cache') if isinstance(p_toks.get('cache'), dict) else {}
                    p_cr = _token_count(p_cache.get('read'))
                    p_cw = _token_count(p_cache.get('write')) or 0
                    p_in = (_token_count(p_toks.get('input')) or 0) + (p_cr or 0) + p_cw
                    p_out = (_token_count(p_toks.get('output')) or 0) + (_token_count(p_toks.get('reasoning')) or 0)
                    if p_in > 0:
                        prompt_tokens = p_in
                    if p_out > 0:
                        completion_tokens = p_out
                    if p_cr is not None:
                        cache_read = p_cr
                    p_reas = _token_count(p_toks.get('reasoning'))
                    if p_reas is not None:
                        reasoning_tokens = p_reas
            if obj.get('model'):
                if isinstance(obj['model'], dict) and obj['model'].get('id'):
                    response_model = str(obj['model']['id'])
                elif isinstance(obj['model'], str):
                    response_model = obj['model']
            usage = obj.get('usage') or {}
            if isinstance(usage, dict) and usage:
                prompt_tokens = int(usage.get('input_tokens') or usage.get('prompt_tokens') or prompt_tokens)
                completion_tokens = int(usage.get('output_tokens') or usage.get('completion_tokens') or completion_tokens)
                measured = _token_count(usage.get('cache_read_input_tokens', usage.get('cached_input_tokens', usage.get('cached_tokens'))))
                if measured is not None:
                    cache_read = measured
                reasoning_count = _token_count(usage.get('reasoning_tokens', usage.get('reasoning_output_tokens')))
                if reasoning_count is not None:
                    reasoning_tokens = reasoning_count
        if collected_text:
            text = collected_text[-1].strip()

    prompt_tokens_estimated = (prompt_tokens <= 0)
    completion_estimated = (completion_tokens <= 0)
    if prompt_tokens == 0:
        prompt_tokens = max(1, len(prompt) // 3)
    if completion_tokens == 0:
        completion_tokens = max(1, len(text) // 3)

    return {
        'text': text,
        'reasoningText': '',
        'responseModel': response_model,
        'systemFingerprint': f'cli:{cli_agent}',
        'promptTokens': prompt_tokens or 0,
        'promptTokensEstimated': prompt_tokens_estimated,
        'completionTokensEstimated': completion_estimated,
        'completionTokens': completion_tokens,
        'cacheReadTokens': cache_read,
        'reasoningTokens': reasoning_tokens,
        'elapsedMs': round(elapsed_ms, 1),
        'codexTurnState': '',
        'safetyBuffering': '',
    }


def _simulate_call(
    *,
    scenario: str,
    model: str,
    prompt: str,
    seed: int,
    reasoning_effort: str | None = None,
    call_idx: int = 0,
    tasks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """100% offline deterministic synthetic model responder for --demo / --smoke."""
    rng = random.Random(hashlib.sha256(f'{scenario}:{model}:{seed}:{call_idx}:{prompt[:40]}'.encode()).hexdigest())
    degraded = scenario in ('degraded', 'relay_swap')
    swapped = scenario == 'relay_swap'

    # Deterministic tokenizer footprint per model family
    base_en = 22 if not swapped else 25
    base_zh = 36 if not swapped else 29
    base_mix = 31 if not swapped else 35
    if TOKENIZER_PROBES[0][1] in prompt:
        pt = base_en + (rng.choice([0, 2]) if swapped and call_idx % 2 == 1 else 0)
    elif TOKENIZER_PROBES[1][1] in prompt:
        pt = base_zh + (rng.choice([0, -2]) if swapped and call_idx % 2 == 1 else 0)
    elif TOKENIZER_PROBES[2][1] in prompt:
        pt = base_mix
    else:
        pt = max(12, len(prompt) // 3)

    text = 'OK'
    reasoning_tokens = 0
    if '1 and 20' in prompt or '1 到 20' in prompt:
        choices = ['7', '13', '17', '12'] if not swapped else ['4', '9', '11', '15']
        weights = [0.72, 0.18, 0.07, 0.03] if not swapped else [0.64, 0.22, 0.09, 0.05]
        text = rng.choices(choices, weights=weights, k=1)[0]
    elif 'common English noun' in prompt:
        choices = ['apple', 'river', 'mountain', 'book'] if not swapped else ['table', 'chair', 'cloud', 'stone']
        text = rng.choices(choices, weights=[0.74, 0.16, 0.07, 0.03], k=1)[0]
    elif tasks:
        key = next((k for k, t in tasks.items() if prompt == t['prompt']), None)
        if key:
            expected = tasks[key]['expected']
            text = expected if key == 'needle' else json.dumps(expected)
            if key == 'effort':
                reasoning_tokens = (24 if degraded else 420) if reasoning_effort == 'high' else 18
            if (degraded and key in ('code', 'json', 'effort')) or (swapped and key == 'needle'):
                text = '[]'

    cache_read = None
    elapsed = (420.0 + rng.uniform(-35, 45)) if not degraded else (980.0 + rng.uniform(-60, 120))
    resp_model = (model if not swapped else ('gpt-4o-mini-relay' if 'gpt' in model.lower() else 'haiku-relay-3'))
    return {
        'text': text,
        'reasoningText': 'step-by-step analysis' if reasoning_tokens > 80 else '',
        'responseModel': resp_model,
        'systemFingerprint': ('fp_demo_verified_01' if not swapped else 'fp_relay_mixed_09'),
        'promptTokens': pt,
        'promptTokensEstimated': False,
        'completionTokens': max(2, len(text) // 2 + reasoning_tokens),
        'cacheReadTokens': cache_read,
        'reasoningTokens': reasoning_tokens,
        'elapsedMs': round(elapsed, 1),
        'codexTurnState': 'sticky-demo-ok' if not swapped else '',
        'safetyBuffering': 'false' if not degraded else 'true',
    }


def _fmt_duration_zh(seconds: float) -> str:
    sec = max(1, int(round(seconds)))
    if sec < 60:
        return f'{sec} 秒'
    mins, rem = divmod(sec, 60)
    return f'{mins} 分 {rem:02d} 秒' if rem else f'{mins} 分钟'


def estimate_probe_eta(
    *,
    mode: str = 'http',
    suite: str = 'full',
    runs: int = 2,
    cli_agent: str = 'codex',
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Estimate probe step count, duration range, and estimated finish clock (HH:MM:SS)."""
    m = 'cli' if str(mode).lower() == 'cli' else 'http'
    s = str(suite).lower()
    if s not in ('quick', 'full'):
        raise ValueError('请选择有效套餐（quick 或 full）')
    eff_runs = max(1, min(3, int(runs or 1)))
    base_steps = 3 * eff_runs + len(BT.NAMES)
    if s == 'full':
        tok_samples = 18 if m == 'http' else 12
        total_steps = base_steps + tok_samples + 1 + (2 if m == 'http' or str(cli_agent).lower() == 'codex' else 0)
        parallel_steps = tok_samples
        serial_steps = total_steps - parallel_steps
    else:
        total_steps = base_steps
        parallel_steps = 0
        serial_steps = total_steps

    if m == 'http':
        per_min, per_max = 0.7, 1.8
        workers = 3
    elif str(cli_agent).lower() == 'ollama':
        per_min, per_max = 2.0, 5.0
        workers = 2
    else:
        per_min, per_max = 4.5, 11.0
        workers = 3

    eff_batches = serial_steps + (parallel_steps / workers if parallel_steps else 0.0)
    min_sec = max(2, int(round(eff_batches * per_min)))
    max_sec = max(min_sec + 3, int(round(eff_batches * per_max)))
    typical_sec = int(round((min_sec + max_sec) / 2.0))
    now = float(now_ts if now_ts is not None else time.time())
    finish_clock = time.strftime('%H:%M:%S', time.localtime(now + typical_sec))
    finish_max = time.strftime('%H:%M:%S', time.localtime(now + max_sec))
    return {
        'mode': m,
        'suite': s,
        'runs': eff_runs,
        'totalSteps': total_steps,
        'minSec': min_sec,
        'maxSec': max_sec,
        'typicalSec': typical_sec,
        'rangeText': f'{_fmt_duration_zh(min_sec)} – {_fmt_duration_zh(max_sec)}',
        'typicalText': _fmt_duration_zh(typical_sec),
        'estimatedFinishClock': finish_clock,
        'estimatedFinishMaxClock': finish_max,
    }


@FB.guarded('probe', estimate_probe_eta)
def run_probe_suite(
    *,
    mode: str,
    suite: str = 'quick',
    group_label: str = '',
    protocol: str = 'openai',
    endpoint: str = '',
    api_key: str = '',
    cli_agent: str = 'codex',
    model: str = '',
    runs: int = 1,
    seed: int | None = None,
    baseline: dict[str, Any] | None = None,
    allow_network: bool = False,
    simulate_scenario: str | None = None,
    limits: dict | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run L1 active micro-probe suite (HTTP API or Local CLI) and score locally."""
    mode = 'cli' if str(mode).lower() == 'cli' else 'http'
    suite = str(suite).lower()
    protocol = probe_protocol(str(protocol).lower(), endpoint) if mode == 'http' else 'openai'
    runs = max(1, min(3, int(runs or 1)))
    total_steps = estimate_probe_eta(mode=mode, suite=suite, runs=runs, cli_agent=cli_agent)['totalSteps']
    group_label = group_name(group_label, api_key) if mode == 'http' else ''
    declared_model, target_key = probe_target(mode, protocol, cli_agent, model, endpoint, group_label)
    baseline = baseline or {}
    if (baseline.get('key') != target_key or baseline.get('version') != BT.VERSION
            or baseline.get('suite') != suite):
        baseline = {}
    used_seed = int(seed) if seed is not None else baseline.get('seed')
    if used_seed is None:
        used_seed = random.SystemRandom().randrange(2**48)
    tasks = BT.generate(used_seed)

    # Enforce offline safety contract: only real external network/CLI if allow_network=True
    # (loopback HTTP URLs are allowed in unit tests without hitting the internet).
    use_sim = bool(simulate_scenario)
    if not use_sim and not allow_network:
        if mode == 'http' and endpoint and _is_loopback_url(endpoint):
            use_sim = False
        else:
            use_sim = True
            simulate_scenario = 'verified'

    if baseline and baseline.get('simulated') != use_sim:
        baseline = {}
    target_label = (
        f'CLI · {cli_agent} ({declared_model})' if mode == 'cli'
        else f'HTTP · {protocol.upper()} ({declared_model})'
    )
    sample_loops = 6 if mode == 'http' else 4
    progress_lock = threading.Lock()
    completed_steps = 0
    call_counter = 0
    opencode_session_id = _new_opencode_session_id() if (mode == 'http' and _is_opencode_url(endpoint)) else None

    def emit_progress(stage: str) -> None:
        if on_progress is not None:
            try:
                on_progress(completed_steps, total_steps, stage)
            except Exception:
                pass

    emit_progress('准备探针任务')

    def dispatch(
        prompt: str,
        *,
        system: str = '',
        max_tokens: int = 64,
        temperature: float | None = 0.0,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        nonlocal call_counter
        with progress_lock:
            idx = call_counter
            call_counter += 1
        if use_sim:
            res = _simulate_call(
                scenario=simulate_scenario or 'verified',
                model=declared_model,
                prompt=prompt,
                seed=used_seed,
                reasoning_effort=reasoning_effort,
                call_idx=idx,
                tasks=tasks,
            )
        elif mode == 'http':
            res = FB.send(_http_call, '能力探针',
                wire_variant='completion_tokens' if protocol=='openai' and re.match(r'^(?:gpt-[5-9]|o[1-9])',declared_model) else 'default',
                deadline=deadline, replay_transient=False,
                timeout=35.0,
                protocol=protocol,
                endpoint=endpoint,
                model=declared_model,
                api_key=api_key,
                prompt=prompt,
                system=system,
                max_tokens=max_tokens,
                temperature=temperature,
                reasoning_effort=reasoning_effort,
                **({'session_id': opencode_session_id} if opencode_session_id else {}),
            )
        else:
            res = FB.send(_cli_call,'CLI 能力探针',
                timeout=min(35, max(.01, deadline-time.monotonic())) if deadline else 35,
                cli_agent=cli_agent,
                model=declared_model,
                prompt=prompt,
                reasoning_effort=reasoning_effort,
            )
        return res

    # A transport fault leaves billing uncertain. Stop queuing new calls;
    # already running requests finish and their metrics remain in the audit.
    stopped = threading.Event()

    def invoke(prompt, *, stage, **kwargs):
        nonlocal completed_steps
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError('用户已取消本次探测')
        if stopped.is_set():
            return dict(text='', promptTokens=0, promptTokensEstimated=True, skipped=True)
        try:
            if deadline and time.monotonic() >= deadline:
                res = dict(text='',promptTokens=0,promptTokensEstimated=True,failure='deadline',timedOut=True)
                stage += ' · 预算耗尽，未发送'
            else:
                res = dispatch(prompt, **kwargs)
        except ProbeTlsError as exc:
            res = dict(text='', promptTokens=0, promptTokensEstimated=True, failure='tls', errorDetail=str(exc))
            stage += ' · TLS 证书校验失败'
        except ProbeTransportError as exc:
            res = dict(text='', promptTokens=0, promptTokensEstimated=True, failure='network', errorDetail=str(exc))
            stage += ' · 网络中断'
        except TimeoutError as exc:
            if not deadline and mode != 'http':
                raise RuntimeError(str(exc) or '探针超时') from None
            res = dict(text='', promptTokens=0, promptTokensEstimated=True, timedOut=True, failure='timeout', errorDetail=str(exc))
            stage += ' · 超时或预算耗尽'
        except ProbeInvalidResponseError as exc:
            res = dict(text='', promptTokens=0, promptTokensEstimated=True, failure='invalid_response', errorDetail=str(exc))
            stage += ' · 无效响应'
        except ProbeProtocolError as exc:
            res = dict(text='', promptTokens=0, promptTokensEstimated=True, failure='protocol', errorDetail=str(exc))
            stage += ' · 协议响应异常'
        except ProbeHttpError as exc:
            prefix = f'HTTP {exc.status_code}' if exc.status_code else 'HTTP 错误'
            res = dict(text='', promptTokens=0, promptTokensEstimated=True, failure='http', httpStatus=exc.status_code, errorDetail=str(exc))
            stage += ' · ' + prefix
        except RuntimeError as exc:
            if mode != 'http' or (cancel_event and cancel_event.is_set()):
                raise
            prefix = re.match(r'HTTP [0-9]{3}', str(exc))
            stage += ' · ' + (prefix[0] if prefix else '接口响应异常')
            res = dict(text='', promptTokens=0, promptTokensEstimated=True, failure='http' if prefix else 'protocol', errorDetail=str(exc))
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError('用户已取消本次探测')
        if use_sim and mode == 'http':
            res['limitField'] = {'responses':'max_output_tokens','openai':'max_tokens','anthropic':'max_tokens','gemini':'maxOutputTokens'}[protocol]
            res['outputLimit'] = kwargs.get('max_tokens',64)
            res['reportedOutput'] = res.get('completionTokens')
            if simulate_scenario == 'budget_over' and kwargs.get('reasoning_effort') == 'high':
                res.update(reportedOutput=2184, completionTokens=2184)
        if mode == 'http' and res.get('failure'):
            stopped.set()
        res['probeStage'] = stage
        with progress_lock:
            completed_steps += 1
            done_now = completed_steps
        if on_progress is not None:
            try:
                on_progress(done_now, total_steps, stage)
            except Exception:
                pass
        return res

    started_at = time.strftime('%Y-%m-%d %H:%M:%S')
    t_start = time.perf_counter()
    deadline = time.monotonic() + 120 if suite == 'quick' else None
    timeouts = 0
    valid_response_steps = 0
    executed_steps = 0
    failures, checks = [], []
    probes_out: list[dict[str, Any]] = []
    latencies: list[float] = []
    tps_samples: list[float] = []
    resp_models: list[str] = []
    sys_fps: list[str] = []
    safety_flags: list[str] = []

    def track(res: dict[str, Any]) -> None:
        nonlocal timeouts, valid_response_steps, executed_steps
        if res.get('skipped'):
            return
        timeouts += int(bool(res.get('timedOut')))
        if res.get('failure') != 'deadline':
            executed_steps += 1
        if res.get('failure'):
            entry = dict(stage=res['probeStage'], reason=res['failure'])
            if res.get('httpStatus') is not None:
                entry['httpStatus'] = res['httpStatus']
            if res.get('errorDetail'):
                entry['detail'] = str(res['errorDetail'])[:200]
            failures.append(entry)
        else:
            valid_response_steps += 1
        if res.get('outputLimit') is not None:
            checks.append(dict(stage=res['probeStage'], field=res['limitField'],
                               limit=res['outputLimit'], reported=res.get('reportedOutput'),
                               attempts=res.get('attempts',1)))
        if res.get('elapsedMs'):
            latencies.append(float(res['elapsedMs']))
            if (res.get('completionTokens')
                    and not res.get('completionTokensEstimated')
                    and res['elapsedMs'] > 0):
                tps_samples.append(res['completionTokens'] / (res['elapsedMs'] / 1000.0))
        if res.get('responseModel'):
            resp_models.append(str(res['responseModel']))
        if res.get('systemFingerprint'):
            sys_fps.append(str(res['systemFingerprint']))
        if res.get('safetyBuffering'):
            safety_flags.append(str(res['safetyBuffering']))

    primary_vec = []
    cap_score = None
    item_results = {}
    # ---- Probe 1: Tokenizer Footprint & Multi-run Route Consistency (MeterPrint) ----
    if not stopped.is_set():
        tok_vectors: list[list[int]] = []
        any_tok_estimated = False
        for _ in range(runs):
            vec: list[int] = []
            for _, txt in TOKENIZER_PROBES:
                r = invoke(
                    f'Count characters and reply OK only.\n{txt}',
                    max_tokens=64,
                    temperature=0.0,
                    reasoning_effort=('low' if mode == 'cli' and cli_agent == 'codex' else None),
                    stage='分词器与协议一致性',
                )
                track(r)
                if r.get('promptTokensEstimated'):
                    any_tok_estimated = True
                vec.append(int(r.get('promptTokens') or 0))
            tok_vectors.append(vec)
        primary_vec = [] if any_tok_estimated else tok_vectors[0]
        tok_stable = (not any_tok_estimated) and (len({tuple(v) for v in tok_vectors}) == 1)
        unique_resp_models = list(dict.fromkeys(m for m in resp_models if m))
        model_consistent = not unique_resp_models or (
            len(unique_resp_models) == 1 and declared_model.casefold() == unique_resp_models[0].casefold())
        if any_tok_estimated:
            tok_score = None
            tok_metric = '未上报真实分词计数'
            tok_detail = (
                f'响应模型：{", ".join(unique_resp_models) or "未返回"} · '
                '通道未返回真实 usage.prompt_tokens，已跳过分词计数一致性断言'
            )
        else:
            tok_score = 100 if (tok_stable and model_consistent) else (60 if tok_stable else 30)
            tok_metric = f'EN/ZH/MIX = {primary_vec}'
            tok_detail = (
                f'响应模型：{", ".join(unique_resp_models) or "未返回"} · '
                f'{runs} 轮分词计数{"一致" if tok_stable else "出现波动"}'
            )
        if runs == 1 and not any_tok_estimated:
            tok_detail = '仅采集一次分词向量，不推断跨轮稳定性'
        probes_out.append({
            'key': 'tokenizer_protocol',
            'name': '分词器与协议一致性（MeterPrint）',
            'status': 'info' if any_tok_estimated else ('pass' if tok_score >= 85 else 'warn'),
            'score': tok_score if runs > 1 and not any_tok_estimated else None,
            'metric': tok_metric,
            'detail': tok_detail,
        })

        labels = []
        for key, name in BT.NAMES.items():
            task = tasks[key]
            response = invoke(task['prompt'], max_tokens=1024, stage='能力筛查 · ' + name)
            track(response)
            ok = None if response.get('truncated') or not response.get('text', '').strip() else BT.grade(response['text'], task['expected'])
            item_results[key] = ok
            labels.append(name + (' —' if ok is None else ' ✓' if ok else ' ✗'))
        valid = [v for v in item_results.values() if v is not None]
        cap_score = round(100 * sum(valid) / len(valid)) if valid else None
        probes_out.append(dict(key='capability_ladder', name='能力筛查 · 四类短题',
                               status='pass' if cap_score == 100 and len(valid) == 4 else 'warn',
                               score=cap_score, metric=f'{sum(valid)}/{len(valid)} 有效题通过',
                               detail=' · '.join(labels) + '。— 表示截断或无答案；单轮不判定能力退化。'))

    # ---- Probe 4: Single-Token Distribution Fingerprint D_JS (One Token Is Enough) ----
    raw_counts = Counter()
    distribution = None
    token_dist: dict[str, float] = {}
    jsd_val: float | None = None
    if suite == 'full' and not stopped.is_set():
        jobs = [(tag, prompt_text) for _ in range(sample_loops) for tag, prompt_text in SINGLE_TOKEN_PROMPTS]
        if use_sim:
            for tag, prompt_text in jobs:
                r = invoke(prompt_text, max_tokens=128, temperature=1.0, stage='单 Token 分布指纹')
                track(r)
                tok = _normalize_single_token(r['text'])
                raw_counts[f'{tag}:{tok if not r.get("truncated") else "<empty>"}'] += 1
        else:
            workers = min(3, len(jobs))
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                fut_map = {
                    pool.submit(
                        invoke,
                        prompt_text,
                        max_tokens=128,
                        temperature=1.0,
                        reasoning_effort=('low' if mode == 'cli' and cli_agent == 'codex' else None),
                        stage='单 Token 分布指纹',
                    ): tag
                    for tag, prompt_text in jobs
                }
                for fut in as_completed(fut_map):
                    tag = fut_map[fut]
                    r = fut.result()
                    if r.get('skipped'):
                        continue
                    track(r)
                    tok = _normalize_single_token(r['text'])
                    raw_counts[f'{tag}:{tok if not r.get("truncated") else "<empty>"}'] += 1
        total_tok = sum(raw_counts.values())
        token_dist = {k: round(v/total_tok, 5) for k, v in sorted(raw_counts.items())}
        distribution = distribution_test(raw_counts, baseline.get('tokenCounts') or {})
        jsd_status = 'info'
        if distribution:
            jsd_val = distribution['jsd']
            jsd_detail = (f"题内精确置换 p={distribution['p']:.3g} · 每题 {sample_loops} 次。"
                          "假设同题样本可交换；不据此推断换模或量化。")
        else:
            jsd_detail = f'采样 {total_tok} 次，缺少完整可比样本。需同通道完整检测基线。'
        probes_out.append({
            'key': 'single_token_jsd',
            'name': '单 Token 分布指纹（One Token Is Enough）',
            'status': jsd_status,
            'score': None,
            'metric': f'D_JS = {jsd_val:.3f}' if jsd_val is not None else f'{len(token_dist)} 特征桶',
            'detail': jsd_detail,
        })

    if suite == 'full' and not stopped.is_set():
        needle = tasks['needle']
        n_res = invoke(needle['prompt'], max_tokens=512, stage='短上下文两跳检索')
        track(n_res)
        hit = n_res['text'].strip() == needle['expected'] if n_res['text'].strip() and not n_res.get('truncated') else None
        probes_out.append(dict(key='context_needle', name='短上下文两跳检索', status='pass' if hit else 'warn',
                               score=None, metric='命中' if hit else ('不可判' if hit is None else '未命中'), detail='仅检查短文本关联，不能推断上下文上限。'))

        if not stopped.is_set() and (mode == 'http' or cli_agent == 'codex'):
            answers = {}
            order = ['low', 'high']
            random.Random(used_seed).shuffle(order)
            for level in order:
                resp = invoke(tasks['effort']['prompt'], max_tokens=2048, temperature=None,
                              reasoning_effort=level, stage='同题档位对照 · ' + level)
                track(resp)
                usable = resp.get('effortSent', True) and not resp.get('truncated') and resp['text'].strip()
                answers[level] = ('对' if BT.grade(resp['text'], tasks['effort']['expected']) else '错') if usable else '不可比'
            probes_out.append(dict(key='reasoning_effort', name='同题档位对照', status='info', score=None,
                                   metric=f'low {answers["low"]} / high {answers["high"]}',
                                   detail='随机次序，等输出上限。仅一对，不能验证推理预算是否兑现。'))

    measured = [c for c in checks if c['reported'] is not None]
    excess = [c for c in measured if c['reported'] > c['limit']]
    budget = dict(checked=len(measured), unavailable=len(checks)-len(measured), over=excess,
                  adapted=sum(c['attempts'] > 1 for c in checks))
    unique_resp_models = list(dict.fromkeys(resp_models))
    model_consistent = len(unique_resp_models) == 1 and declared_model.casefold() == unique_resp_models[0].casefold()
    baseline_diff = None
    if not stopped.is_set() and baseline and baseline.get('seed') == used_seed:
        base_vec = baseline.get('tokenizerVector') or []
        pairs = BT.paired(baseline.get('items') or {}, item_results)
        baseline_diff = dict(baselineRunId=baseline['runId'], savedAt=baseline.get('savedAt'),
                             tokenizerMatched=(base_vec == primary_vec) if base_vec and primary_vec else None,
                             baseTokenizerVector=base_vec, jsd=jsd_val, capabilityDelta=pairs['delta'], **pairs)

    # Legacy numeric field is now an alias of the capability score only, never an average.
    overall_score = cap_score
    failure_breakdown = Counter(f['reason'] for f in failures)
    cap_passed = sum(1 for v in item_results.values() if v is True)
    cap_failed = sum(1 for v in item_results.values() if v is False)
    cap_inconclusive = sum(1 for v in item_results.values() if v is None)
    if cap_failed:
        failure_breakdown['capability_failed'] = cap_failed
    if cap_inconclusive and not failures:
        failure_breakdown['inconclusive'] = cap_inconclusive
    non_deadline_failures = sum(1 for f in failures if f['reason'] != 'deadline')
    passed_steps = max(0, valid_response_steps - cap_failed)
    failed_steps = non_deadline_failures + cap_failed
    unexecuted_steps = max(0, total_steps - executed_steps)

    if any(f['reason'] == 'tls' for f in failures):
        authenticity, verdict_label = 'watch', 'TLS 证书校验失败，未完成检测'
    elif any(f['reason'] in ('invalid_response', 'protocol') for f in failures):
        authenticity, verdict_label = 'watch', '接口返回无效或异常响应，无法判定'
    elif failures:
        authenticity, verdict_label = 'watch', '采样不完整，未完成项不计错'
    elif valid_response_steps == 0:
        authenticity, verdict_label = 'watch', '未获得有效模型响应'
    elif unique_resp_models and not model_consistent:
        authenticity, verdict_label = 'mismatch', '响应标识不同，需核对别名'
    elif baseline_diff and baseline_diff['tokenizerMatched'] is False:
        authenticity, verdict_label = 'watch', '分词向量变化'
    elif cap_score != 100 or None in item_results.values():
        authenticity, verdict_label = 'watch', '能力题待复测'
    else:
        authenticity, verdict_label = 'unassessed', '本轮四题通过'

    fp_raw = json.dumps({
        'resp': unique_resp_models,
        'tok': primary_vec,
        'top': sorted(token_dist.items())[:5],
    }, ensure_ascii=False, sort_keys=True)
    fingerprint_id = hashlib.sha256(fp_raw.encode('utf-8')).hexdigest()[:12]

    duration_s = round(time.perf_counter() - t_start, 2)
    mean_request_ms = round(sum(latencies) / len(latencies), 1) if latencies else None
    avg_tps = round(sum(tps_samples) / len(tps_samples), 1) if tps_samples else None

    return {
        'id': f'probe-{uuid.uuid4().hex[:8]}',
        'at': started_at,
        'durationSeconds': duration_s,
        'timeoutCount': timeouts,
        'transportFailures': failures,
        'failureBreakdown': dict(failure_breakdown),
        'budgetAudit': budget,
        'completedSteps': completed_steps,
        'executedSteps': executed_steps,
        'validResponseSteps': valid_response_steps,
        'passedSteps': passed_steps,
        'failedSteps': failed_steps,
        'unexecutedSteps': unexecuted_steps,
        'stepSummary': {
            'total': total_steps,
            'executed': executed_steps,
            'validResponses': valid_response_steps,
            'passed': passed_steps,
            'failed': failed_steps,
            'unexecuted': unexecuted_steps,
        },
        'notStarted': total_steps - completed_steps + sum(f['reason'] == 'deadline' for f in failures),
        'totalSteps': total_steps,
        'simulated': use_sim,
        'mode': mode,
        'suite': suite,
        'protocol': protocol if mode == 'http' else f'cli:{cli_agent}',
        'cliAgent': cli_agent if mode == 'cli' else '',
        'endpointHost': (urllib.parse.urlparse(endpoint).hostname if mode == 'http' and endpoint else ('offline-fixture' if use_sim else '')),
        'targetKey': target_key,
        'groupLabel': group_label,
        'targetLabel': target_label,
        'declaredModel': declared_model,
        'responseModels': unique_resp_models,
        'systemFingerprints': list(dict.fromkeys(sys_fps)),
        'safetyBuffering': any(f.lower() == 'true' for f in safety_flags),
        'fingerprintId': fingerprint_id,
        'tokenizerVector': primary_vec,
        'tokenDistribution': token_dist,
        'tokenCounts': dict(raw_counts),
        'distributionTest': distribution,
        'jsd': jsd_val,
        'items': item_results,
        'version': BT.VERSION,
        'identityLabel': ('标识相同' if model_consistent else '标识不同') if unique_resp_models else '未上报',
        'overallScore': overall_score,
        'capabilityScore': cap_score,
        'authenticity': authenticity,
        'verdictLabel': verdict_label,
        'meanRequestMs': mean_request_ms,
        'ttftMs': None,
        'tps': avg_tps,
        'seed': used_seed,
        'runs': runs,
        'probes': probes_out,
        'baselineDiff': baseline_diff,
    }


def build_demo_probe_runs() -> tuple[list[dict[str, Any]], str]:
    """Generate two deterministic offline demo probe runs (1 verified baseline + 1 relay-swap example)."""
    base_run = run_probe_suite(
        mode='cli',
        suite='full',
        cli_agent='codex',
        model='gpt-6-luna',
        runs=2,
        seed=202612,
        allow_network=False,
        simulate_scenario='verified',
    )
    base_run['id'] = 'probe-demo-baseline'
    base_run['at'] = '2026-12-14 18:10:00'

    drift_run = run_probe_suite(
        mode='http',
        suite='full',
        protocol='openai',
        endpoint='https://relay-demo.invalid/v1/chat/completions',
        model='gpt-6-luna',
        runs=2,
        seed=202614,
        allow_network=False,
        simulate_scenario='relay_swap',
    )
    drift_run['id'] = 'probe-demo-relay'
    drift_run['at'] = '2026-12-14 18:28:00'
    return [drift_run, base_run], base_run['id']
