"""Local 127.0.0.1 Transparent Observation Proxy for Desktop LLM Clients.

Pure Python standard library (`http.server` + `http.client`), zero new dependencies.
STRICT SECURITY & PRIVACY CONTRACT:
- OFF by default; starts strictly on explicit user action and stops cleanly on exit.
- Binds ONLY to `127.0.0.1` (never 0.0.0.0).
- Transparently forwards OpenAI-compatible (`/v1/chat/completions`, `/v1/responses`, `/v1/models`)
  and Anthropic (`/v1/messages`) requests including real-time SSE streaming.
- NEVER logs, persists, or returns API keys, Authorization headers, cookies, or message bodies.
- Extracts only sanitized telemetry: requested vs response model, `system_fingerprint`,
  `prompt_tokens` / `completion_tokens` / `cache_read_input_tokens`, TTFT, TPS,
  and non-sensitive gateway/rate-limit response headers.
"""
from __future__ import annotations

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import hashlib
import secrets
import statistics
import ssl
import threading
import time
import urllib.parse
import uuid
from typing import Any

_NOTABLE_HEADER_KEYS = (
    'server',
    'via',
    'cf-ray',
    'x-request-id',
    'x-codex-turn-state',
    'x-codex-safety-buffering-enabled',
    'x-oneapi-request-id',
    'x-oneapi-channel',
    'x-newapi-channel',
    'x-proxy-provider',
    'x-ratelimit-limit-requests',
    'x-ratelimit-remaining-requests',
    'anthropic-ratelimit-requests-limit',
    'openai-organization',
    'openai-processing-ms',
)

_HOP_BY_HOP = frozenset({
    'connection',
    'keep-alive',
    'proxy-authenticate',
    'proxy-authorization',
    'te',
    'trailers',
    'transfer-encoding',
    'upgrade',
    'host',
    'content-length',
})


def _models_consistent(req_model: str, resp_model: str) -> bool:
    if not req_model or not resp_model:
        return True
    a = req_model.strip().lower().split('/')[-1].split(':')[0]
    b = resp_model.strip().lower().split('/')[-1].split(':')[0]
    return bool(a and b) and a == b


def _visible_text(obj):
    if not isinstance(obj,dict):
        return False
    if obj.get("type")=="response.output_text.delta":
        return isinstance(obj.get("delta"),str) and bool(obj["delta"])
    if obj.get("type")=="content_block_delta":
        d=obj.get("delta")
        return isinstance(d,dict) and d.get("type")=="text_delta" and bool(d.get("text"))
    choices=obj.get("choices")
    if isinstance(choices,list) and choices and isinstance(choices[0],dict):
        delta=choices[0].get("delta")
        return isinstance(delta,dict) and isinstance(delta.get("content"),str) and bool(delta["content"])
    return False


def _comparison_group(request,salt):
    # Ephemeral cohort key for similar inputs. Neither the key nor any text
    # is exposed to the UI, saved to disk or used as proof of a cache hit.
    if request.get("tools") or request.get("previous_response_id"):
        return None
    body=[request.get(k) for k in ("system","instructions","messages","input")]
    prefix=json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(",",":"))[:2048]
    if len(prefix)<2048:
        return None
    opts={k:request.get(k) for k in ("model","temperature","top_p","max_tokens","max_output_tokens",
                                        "max_completion_tokens","thinking","reasoning","reasoning_effort")}
    return hashlib.blake2b(json.dumps([prefix,opts],sort_keys=True).encode(),key=salt,digest_size=16).digest()


def _joint_change(events):
    """Three warm samples followed by two comparable shifts. Never an identity verdict."""
    if len(events)<5:
        return False
    recent=events[:5]
    if (not recent[0].get('_group') or len({(e.get('_group'),e['protocol'],e['path']) for e in recent})!=1
            or recent[0]['_time']-recent[-1]['_time']>120):
        return False
    for e in recent:
        read=e['cacheReadTokens']
        if (e['statusCode']!=200 or e['simulated'] or not e['streamed'] or not e['streamTps']
                or e['completionTokens']<128 or e['reasoningTokens'] or e['promptTokens']<2048
                or read is None or not 0<=read<=e['promptTokens']):
            return False
    for k in ('promptTokens','completionTokens'):
        if max(e[k] for e in recent)>1.2*min(e[k] for e in recent):
            return False
    old,new=recent[2:],recent[:2]
    speeds=[e['streamTps'] for e in old]
    ref=statistics.median(speeds)
    if max(speeds)>1.3*min(speeds):
        return False
    def shifted(k):
        start={e[k] for e in old}
        end={e[k] for e in new}
        return len(start)==len(end)==1 and start!=end and not (start|end)&{'','—',None}
    return (all(e['cacheReadTokens']>=.6*e['promptTokens'] for e in old)
            and all(e['cacheReadTokens']<=.1*e['promptTokens'] for e in new)
            and (all(e['streamTps']<.60*ref for e in new) or all(e['streamTps']>1.65*ref for e in new))
            and (shifted('systemFingerprint') or shifted('responseModel')))


def _parse_json_telemetry(obj: dict[str, Any], protocol: str, state: dict[str, Any]) -> None:
    if not isinstance(obj, dict):
        return
    if obj.get('model'):
        state['responseModel'] = str(obj['model'])
    if obj.get('system_fingerprint'):
        state['systemFingerprint'] = str(obj['system_fingerprint'])

    # Anthropic streaming message_start / message_delta
    msg = obj.get('message')
    if isinstance(msg, dict):
        if msg.get('model'):
            state['responseModel'] = str(msg['model'])
        if isinstance(msg.get('usage'), dict):
            _extract_usage(msg['usage'], protocol, state)

    if isinstance(obj.get('usage'), dict):
        _extract_usage(obj['usage'], protocol, state)

    # OpenAI Responses API (`response.completed`)
    resp = obj.get('response')
    if isinstance(resp, dict):
        if resp.get('model'):
            state['responseModel'] = str(resp['model'])
        if isinstance(resp.get('usage'), dict):
            _extract_usage(resp['usage'], protocol, state)


def _extract_usage(usage: dict[str, Any], protocol: str, state: dict[str, Any]) -> None:
    from probe_runner import _meter_usage
    pt, cache_read, cache_write = _meter_usage(usage, protocol)
    ct = usage.get('completion_tokens') or usage.get('output_tokens')
    if isinstance(pt, int) and pt > 0:
        state['promptTokens'] = pt
    if isinstance(ct, int) and ct > 0:
        state['completionTokens'] = ct
    ct_det = usage.get('completion_tokens_details') or {}
    if isinstance(cache_read, int) and cache_read >= 0:
        state['cacheReadTokens'] = max(int(state.get('cacheReadTokens') or 0), cache_read)
    r_tok = (
        usage.get('thinking_tokens')
        or (ct_det.get('reasoning_tokens') if isinstance(ct_det, dict) else None)
    )
    if isinstance(r_tok, int) and r_tok > 0:
        state['reasoningTokens'] = r_tok


class LocalObservationProxy:
    """Thread-safe 127.0.0.1 HTTP/SSE transparent proxy for inspecting desktop LLM traffic."""

    def __init__(self, *, allow_external: bool = False):
        self.allow_external = bool(allow_external)
        self._lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._port = 0
        self._upstream_url = ''
        self._upstream_parsed: urllib.parse.ParseResult | None = None
        self._events: list[dict[str, Any]] = []
        self._started_at = ''

    def _validate_upstream(self, upstream_url: str) -> urllib.parse.ParseResult:
        raw = str(upstream_url or '').strip().rstrip('/')
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise ValueError('请填写有效的上游 Base URL（例如 https://api.openai.com 或 https://relay.example.com）')
        is_loopback = parsed.hostname in ('127.0.0.1', 'localhost', '::1')
        if not self.allow_external and not is_loopback:
            raise ValueError('当前为离线演示模式，仅允许回环测试地址或点击「模拟桌面端流量」体验')
        return parsed

    def start(self, *, upstream_url: str, port: int = 0) -> dict[str, Any]:
        with self._lock:
            if self._running:
                self.stop()
            parsed = self._validate_upstream(upstream_url)
            listen_port = int(port or 0)
            if listen_port != 0 and not (1024 <= listen_port <= 65535):
                raise ValueError('本机监听端口需在 1024–65535 之间（填 0 则自动分配）')

            proxy_ref = self
            salt = secrets.token_bytes(16)

            class _ProxyHandler(BaseHTTPRequestHandler):
                protocol_version = 'HTTP/1.1'

                def log_message(self, format, *args):
                    return

                def do_GET(self):
                    self._handle_forward('GET')

                def do_POST(self):
                    self._handle_forward('POST')

                def do_OPTIONS(self):
                    self.send_response(204)
                    self.send_header('Content-Length', '0')
                    self.end_headers()

                def _handle_forward(self, method: str) -> None:
                    t0 = time.perf_counter()
                    length = int(self.headers.get('Content-Length') or 0)
                    req_body = self.rfile.read(length) if length > 0 else b''

                    req_model = ''
                    stream_req = False
                    group = None
                    protocol = 'anthropic' if '/messages' in self.path.lower() else (
                        'responses' if '/responses' in self.path.lower() else 'openai')
                    if req_body and method == 'POST':
                        try:
                            jreq = json.loads(req_body.decode('utf-8', errors='replace'))
                            if isinstance(jreq, dict):
                                req_model = str(jreq.get('model') or '')
                                stream_req = bool(jreq.get('stream'))
                                group = _comparison_group(jreq,salt) if stream_req else None
                        except ValueError:
                            pass

                    up = proxy_ref._upstream_parsed
                    assert up is not None
                    base_path = up.path.rstrip('/')
                    # Avoid duplicating /v1 if upstream already ends with /v1 and client sends /v1/...
                    req_path = self.path
                    if base_path.endswith('/v1') and req_path.startswith('/v1/'):
                        target_path = base_path + req_path[3:]
                    else:
                        target_path = base_path + req_path

                    fwd_headers: dict[str, str] = {}
                    for k, v in self.headers.items():
                        lk = k.lower()
                        if lk in _HOP_BY_HOP or lk == 'accept-encoding':
                            continue
                        fwd_headers[k] = v
                    fwd_headers['Host'] = up.netloc
                    fwd_headers['Accept-Encoding'] = 'identity'

                    conn: http.client.HTTPConnection | None = None
                    try:
                        if up.scheme == 'https':
                            ctx = ssl.create_default_context()
                            conn = http.client.HTTPSConnection(up.hostname, up.port or 443, timeout=120, context=ctx)
                        else:
                            conn = http.client.HTTPConnection(up.hostname, up.port or 80, timeout=120)
                        conn.request(method, target_path, body=req_body if req_body else None, headers=fwd_headers)
                        up_resp = conn.getresponse()

                        status_code = up_resp.status
                        content_type = up_resp.getheader('Content-Type', '')
                        is_sse = 'text/event-stream' in content_type.lower() or stream_req
                        notable: dict[str, str] = {}
                        for hk, hv in up_resp.getheaders():
                            lhk = hk.lower()
                            if lhk in _NOTABLE_HEADER_KEYS or lhk.startswith(('x-oneapi', 'x-newapi', 'x-codex')):
                                notable[lhk] = str(hv)[:120]

                        telemetry: dict[str, Any] = {
                            'responseModel': '', '_group':group,
                            'systemFingerprint': '',
                            'promptTokens': 0,
                            'completionTokens': 0,
                            'cacheReadTokens': None,
                            'reasoningTokens': 0,
                        }

                        if is_sse:
                            self.send_response(status_code)
                            for hk, hv in up_resp.getheaders():
                                lhk = hk.lower()
                                if lhk in _HOP_BY_HOP:
                                    continue
                                self.send_header(hk, hv)
                            self.send_header('Connection', 'close')
                            self.end_headers()

                            ttft_ms = None
                            buf = b''
                            while True:
                                chunk = up_resp.read1(4096)
                                if not chunk:
                                    break
                                received_ms = (time.perf_counter()-t0)*1000.0
                                self.wfile.write(chunk)
                                self.wfile.flush()
                                buf += chunk
                                while b'\n' in buf:
                                    raw_line, buf = buf.split(b'\n', 1)
                                    sline = raw_line.decode('utf-8', errors='replace').strip()
                                    if sline.startswith('data:'):
                                        payload_str = sline[5:].strip()
                                        if payload_str and payload_str != '[DONE]':
                                            try:
                                                obj=json.loads(payload_str)
                                                if _visible_text(obj):
                                                    if ttft_ms is None:
                                                        ttft_ms=received_ms
                                                    telemetry['_lastTextMs']=received_ms
                                                _parse_json_telemetry(obj,protocol,telemetry)
                                            except ValueError:
                                                pass
                            total_ms = (time.perf_counter() - t0) * 1000.0
                        else:
                            resp_bytes = up_resp.read()
                            total_ms = (time.perf_counter()-t0)*1000.0
                            if resp_bytes and 'json' in content_type.lower():
                                try:
                                    _parse_json_telemetry(json.loads(resp_bytes.decode('utf-8', errors='replace')), protocol, telemetry)
                                except ValueError:
                                    pass
                            if method == 'POST':
                                proxy_ref._record_event(
                                    path=self.path,
                                    protocol=protocol,
                                    requested_model=req_model,
                                    telemetry=telemetry,
                                    status_code=status_code,
                                    streamed=False,
                                    ttft_ms=None,
                                    total_ms=round(total_ms, 1),
                                    notable_headers=notable,
                                )
                            self.send_response(status_code)
                            for hk, hv in up_resp.getheaders():
                                lhk = hk.lower()
                                if lhk in _HOP_BY_HOP:
                                    continue
                                self.send_header(hk, hv)
                            self.send_header('Content-Length', str(len(resp_bytes)))
                            self.send_header('Connection', 'close')
                            self.end_headers()
                            self.wfile.write(resp_bytes)
                            self.wfile.flush()
                            return

                        if method == 'POST':
                            proxy_ref._record_event(
                                path=self.path,
                                protocol=protocol,
                                requested_model=req_model,
                                telemetry=telemetry,
                                status_code=status_code,
                                streamed=is_sse,
                                ttft_ms=round(ttft_ms, 1) if ttft_ms is not None else None,
                                total_ms=round(total_ms, 1),
                                notable_headers=notable,
                            )
                    except Exception as exc:
                        err = json.dumps({'error': {'message': f'Bench local proxy upstream error: {type(exc).__name__}'}}).encode('utf-8')
                        try:
                            self.send_response(502)
                            self.send_header('Content-Type', 'application/json')
                            self.send_header('Content-Length', str(len(err)))
                            self.send_header('Connection', 'close')
                            self.end_headers()
                            self.wfile.write(err)
                        except OSError:
                            pass
                    finally:
                        if conn is not None:
                            try:
                                conn.close()
                            except Exception:
                                pass

            try:
                server = ThreadingHTTPServer(('127.0.0.1', listen_port), _ProxyHandler)
            except OSError as exc:
                raise RuntimeError(f'无法监听 127.0.0.1:{listen_port}：{exc}') from None
            server.daemon_threads = True
            self._server = server
            self._port = int(server.server_address[1])
            self._upstream_url = str(upstream_url).strip().rstrip('/')
            self._upstream_parsed = parsed
            self._running = True
            self._started_at = time.strftime('%H:%M:%S')
            self._thread = threading.Thread(target=server.serve_forever, daemon=True, name='bench-local-proxy')
            self._thread.start()
            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            srv = self._server
            self._server = None
            self._running = False
            self._port = 0
            if srv is not None:
                try:
                    srv.shutdown()
                    srv.server_close()
                except Exception:
                    pass
            return self.status()

    def clear_events(self) -> dict[str, Any]:
        with self._lock:
            self._events.clear()
            return self.status()

    def _record_event(
        self,
        *,
        path: str,
        protocol: str,
        requested_model: str,
        telemetry: dict[str, Any],
        status_code: int,
        streamed: bool,
        ttft_ms: float | None,
        total_ms: float,
        notable_headers: dict[str, str],
        simulated: bool = False,
    ) -> None:
        resp_model = str(telemetry.get('responseModel') or '')
        mismatch = not _models_consistent(requested_model, resp_model)
        ct = int(telemetry.get('completionTokens') or 0)
        tps = round(ct / (total_ms / 1000.0), 1) if ct > 0 and total_ms > 50 else None
        start = ttft_ms if streamed else None
        span = (telemetry.get('_lastTextMs') or 0) - (start or 0)
        ev = {
            '_group':telemetry.get('_group'),'_time':time.monotonic(),
            'streamTps':round(ct*1000/span,1) if start is not None and span>250 and ct>0 else None,
            'modelComparable':bool(requested_model and resp_model),
            'id': f'px-{uuid.uuid4().hex[:7]}',
            'at': time.strftime('%H:%M:%S'),
            'path': urllib.parse.urlsplit(path).path,
            'protocol': protocol,
            'requestedModel': requested_model or '—',
            'responseModel': resp_model or '—',
            'modelMismatch': mismatch,
            'systemFingerprint': str(telemetry.get('systemFingerprint') or ''),
            'promptTokens': int(telemetry.get('promptTokens') or 0),
            'completionTokens': ct,
            'cacheReadTokens': telemetry.get('cacheReadTokens'),
            'reasoningTokens': int(telemetry.get('reasoningTokens') or 0),
            'ttftMs': start,
            'totalMs': total_ms,
            'tps': tps,
            'statusCode': status_code,
            'streamed': streamed,
            'notableHeaders': notable_headers,
            'simulated': simulated,
        }
        with self._lock:
            self._events.insert(0, ev)
            del self._events[50:]

    def simulate_demo_traffic(self) -> dict[str, Any]:
        """Inject 3 deterministic sanitized desktop proxy observations for offline Demo preview."""
        with self._lock:
            self._events.clear()
            samples = [
                (
                    '/v1/messages', 'anthropic', 'claude-opus-4-6',
                    {'responseModel': 'claude-opus-4-6', 'systemFingerprint': 'fp_relay_ch08',
                     'promptTokens': 4280, 'completionTokens': 312, 'cacheReadTokens': 0, 'reasoningTokens': 42},
                    200, True, 610.0, 4820.0,
                    {'via': '1.1 one-api-gateway', 'x-oneapi-channel': 'ch-08-mix', 'cf-ray': '8f1a2c3d-SIN'},
                ),
                (
                    '/v1/messages', 'anthropic', 'claude-opus-4-6',
                    {'responseModel': 'qwen3.5-plus-20260420', 'systemFingerprint': 'fp_qwen_pool_02',
                     'promptTokens': 5110, 'completionTokens': 268, 'cacheReadTokens': 0, 'reasoningTokens': 0},
                    200, True, 440.0, 3150.0,
                    {'via': '1.1 one-api-gateway', 'x-oneapi-channel': 'ch-14-fallback', 'cf-ray': '8f1a2e9b-SIN'},
                ),
                (
                    '/v1/chat/completions', 'openai', 'gpt-5.5',
                    {'responseModel': 'gpt-5.5', 'systemFingerprint': 'fp_oai_prod_91',
                     'promptTokens': 3640, 'completionTokens': 410, 'cacheReadTokens': 2980, 'reasoningTokens': 190},
                    200, True, 320.0, 4050.0,
                    {'x-codex-turn-state': 'sticky-ok', 'openai-processing-ms': '285'},
                ),
            ]
            for s in samples:
                self._record_event(
                    path=s[0], protocol=s[1], requested_model=s[2], telemetry=s[3],
                    status_code=s[4], streamed=s[5], ttft_ms=s[6], total_ms=s[7],
                    notable_headers=s[8], simulated=True,
                )
            return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            evs = list(self._events)
            mismatches = sum(1 for e in evs if e.get('modelMismatch'))
            fps = list(dict.fromkeys(e['systemFingerprint'] for e in evs if e.get('systemFingerprint')))
            resp_models = list(dict.fromkeys(e['responseModel'] for e in evs if e.get('responseModel') and e['responseModel'] != '—'))
            zero_cache = sum(1 for e in evs if e.get('promptTokens', 0) >= 1500 and e.get('cacheReadTokens') == 0)
            ttfts = [e['ttftMs'] for e in evs if isinstance(e.get('ttftMs'), (int, float))]
            alerts: list[str] = []
            joint = _joint_change(evs)
            if joint:
                alerts.append('相近输入下连续两次同时出现缓存下降、输出速度变化与标识切换。建议主动复测。')
            if mismatches > 0:
                alerts.append(f'观测到 {mismatches} 次请求/响应模型名不一致，需核对别名与路由')
            if len(fps) >= 2:
                alerts.append(f'检测到 {len(fps)} 个不同 system_fingerprint，仅作环境变动提示')
            if zero_cache >= 2:
                alerts.append(f'{zero_cache} 次长输入报告缓存读取为 0（仅作被动计量观察）')
            return {
                'running': self._running,
                'listenUrl': f'http://127.0.0.1:{self._port}' if self._running and self._port else '',
                'port': self._port,
                'upstreamUrl': self._upstream_url,
                'startedAt': self._started_at,
                'allowExternal': self.allow_external,
                'totalRequests': len(evs),
                'mismatchCount': mismatches,
                'uniqueResponseModels': resp_models[:6],
                'uniqueFingerprints': fps[:6],
                'avgTtftMs': round(sum(ttfts) / len(ttfts), 1) if ttfts else None,
                'alerts': alerts,
                'jointReview':joint,
                'events': [{k:v for k,v in e.items() if not k.startswith('_')} for e in evs[:20]],
            }
