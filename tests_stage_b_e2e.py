"""Stage B B08 real backend + real frontend (headless Chromium/Edge CDP) E2E integration tests.

Exercises the merged backend (`backend_server.py`, `app/fingerprint_service.py`,
`app/fingerprint_events.py`, `app/fingerprint_diff.py`) together with the real vanilla JS/CSS
frontend (`web/index.html`, `web/app.js`, `web/fingerprint-state.js`, `web/fingerprint.js`,
`web/fingerprint-views.js`, `web/fingerprint-workbench.js`, `web/fingerprint-workbench.css`)
over real HTTP + WebSocket connections with zero mocks of Agent Bench API routes.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from typing import Any

import pytest
import uvicorn
import websockets

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / 'app'
for p in (str(ROOT), str(APP_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import backend_server as BS  # noqa: E402
import bench_tasks as BT  # noqa: E402
import dubias_detector as DD  # noqa: E402
import fingerprint_evidence as E  # noqa: E402
import fingerprint_history as H  # noqa: E402
import fingerprint_merge as M  # noqa: E402
import fingerprint_plan as P  # noqa: E402
import fingerprint_report as R  # noqa: E402
import fingerprint_verify as FV  # noqa: E402
import probe_runner as PB  # noqa: E402
import provider_presets as providers  # noqa: E402
import six_checks as SC  # noqa: E402
import specific_probes as SP  # noqa: E402
from tests_service_execution import completion, run as run_svc  # noqa: E402
from tests_service_foundations import MODEL  # noqa: E402
from tests_service_history import CLEAN, pin  # noqa: E402

V123_BASELINE_SCORER_HASH = 'd34b854dc4689bd82d9d76d059f4c85374c94a11dd085bdb37de9d9dcd07236e'
FORBIDDEN_L4_CLAIMS = (
    '官方认证',
    'L4 通过',
    'L4通过',
    '供应商身份证明',
    '官方已验证',
    '确认模型未掉包',
    '已证明服务商身份',
)
HEAD = {'X-Bench-Fingerprint': '1'}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


def _find_browser() -> str:
    candidates = [
        Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'))
        / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe',
        Path(os.environ.get('ProgramFiles', r'C:\Program Files'))
        / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe',
        Path(os.environ.get('ProgramFiles', r'C:\Program Files'))
        / 'Google' / 'Chrome' / 'Application' / 'chrome.exe',
        Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'))
        / 'Google' / 'Chrome' / 'Application' / 'chrome.exe',
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    raise RuntimeError('Headless Edge or Chrome is required for B08 real browser E2E tests')


class _LiveBackendServer:
    """Runs real FastAPI + WebSocket backend on an ephemeral loopback port."""

    def __init__(self, state: BS.BenchBackendState):
        self.state = state
        self.port = _free_port()
        self.base_url = f'http://127.0.0.1:{self.port}'
        self._app = BS.create_app(state)
        cfg = uvicorn.Config(
            self._app,
            host='127.0.0.1',
            port=self.port,
            log_level='error',
            access_log=False,
        )
        self._server = uvicorn.Server(cfg)
        self._server.install_signal_handlers = lambda: None
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def start(self) -> '_LiveBackendServer':
        self._thread.start()
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                with self._opener.open(f'{self.base_url}/api/ready', timeout=1) as resp:
                    if resp.status == 200:
                        return self
            except Exception:
                time.sleep(0.05)
        raise RuntimeError('Real Uvicorn backend failed to become ready')

    def stop(self) -> None:
        time.sleep(0.05)
        self._server.should_exit = True
        self._thread.join(timeout=6)
        self.state.stop()

    def api_post(self, path: str, body: dict | None = None, *, headers: dict | None = None) -> tuple[int, dict]:
        req_headers = {'Content-Type': 'application/json', **HEAD, **(headers or {})}
        data = json.dumps(body or {}, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(f'{self.base_url}{path}', data=data, headers=req_headers, method='POST')
        try:
            with self._opener.open(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode('utf-8', errors='replace')
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {'detail': raw}
            return exc.code, parsed

    def api_get(self, path: str) -> tuple[int, dict]:
        with self._opener.open(f'{self.base_url}{path}', timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))


class _MultiProtocolStub:
    """Localhost HTTP stub supporting OpenAI Chat, Responses, Anthropic Messages, Gemini Native,
    plus /models, controllable slow gate for cancel/reload tests, and transient 429 retry tests."""

    def __init__(self):
        self.inference_calls: list[dict[str, Any]] = []
        self.model_calls: list[dict[str, Any]] = []
        self.models_payload: list[dict[str, Any]] = [
            {'id': MODEL, 'context_length': 128000, 'input_modalities': ['text']},
            {'id': 'gpt-6.3-astra', 'context_length': 200000, 'input_modalities': ['text', 'image']},
            {'id': CLEAN, 'context_length': 128000, 'input_modalities': ['text']},
        ]
        self.fail_first_n: int = 0
        self.fail_status: int = 429
        self.block_gate: threading.Event | None = None
        self.block_reached: threading.Event = threading.Event()
        self.block_only_first: bool = True
        self._blocked_once: bool = False
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ''

    def reset_counters(self) -> None:
        with self._lock:
            self.inference_calls.clear()
            self.model_calls.clear()
            self.fail_first_n = 0
            self.block_gate = None
            self.block_reached.clear()
            self._blocked_once = False

    def start(self) -> '_MultiProtocolStub':
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code: int, obj: dict):
                encoded = json.dumps(obj, ensure_ascii=False).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self):
                with stub._lock:
                    stub.model_calls.append({'path': self.path})
                    items = list(stub.models_payload)
                if '/gemini/' in self.path:
                    self._send(200, {'models': [{'name': f'models/{m["id"]}', 'inputTokenLimit': m.get('context_length', 128000)} for m in items]})
                else:
                    self._send(200, {'data': items})

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length).decode('utf-8', errors='replace') if length else '{}'
                try:
                    data = json.loads(raw)
                except Exception:
                    data = {}

                gate = None
                fail_code = None
                with stub._lock:
                    idx = len(stub.inference_calls)
                    stub.inference_calls.append({'path': self.path, 'body': data})
                    if stub.fail_first_n > 0:
                        stub.fail_first_n -= 1
                        fail_code = stub.fail_status
                    elif stub.block_gate is not None and (not stub.block_only_first or not stub._blocked_once):
                        stub._blocked_once = True
                        gate = stub.block_gate
                        stub.block_reached.set()

                if gate is not None:
                    gate.wait(timeout=15.0)

                if fail_code is not None:
                    self._send(fail_code, {'error': {'message': 'synthetic transient error'}})
                    return

                model_name = str(data.get('model') or MODEL)
                if '/anthropic/' in self.path or self.path.endswith('/messages'):
                    body = {
                        'id': f'msg-stub-{idx}',
                        'model': model_name,
                        'stop_reason': 'end_turn',
                        'content': [{'type': 'text', 'text': 'OK'}],
                        'usage': {'input_tokens': 24, 'output_tokens': 6},
                    }
                elif '/responses/' in self.path or self.path.endswith('/responses'):
                    body = {
                        'id': f'resp-stub-{idx}',
                        'model': model_name,
                        'status': 'completed',
                        'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'OK'}]}],
                        'usage': {'input_tokens': 24, 'output_tokens': 6},
                    }
                elif '/gemini/' in self.path or ':generateContent' in self.path:
                    body = {
                        'modelVersion': model_name,
                        'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': 'OK'}]}}],
                        'usageMetadata': {'promptTokenCount': 24, 'candidatesTokenCount': 6},
                    }
                else:
                    body = {
                        'id': f'chatcmpl-stub-{idx}',
                        'model': model_name,
                        'system_fingerprint': 'fp_e2e_node_a',
                        'choices': [{'message': {'role': 'assistant', 'content': 'OK'}, 'finish_reason': 'stop'}],
                        'usage': {'prompt_tokens': 24, 'completion_tokens': 6},
                    }
                self._send(200, body)

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base_url = f'http://127.0.0.1:{self._httpd.server_port}'
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)


class _CDPPage:
    """Minimal synchronous wrapper around a single Chrome DevTools Protocol tab."""

    def __init__(self, browser: '_HeadlessBrowser', ws_url: str, target_id: str):
        self._browser = browser
        self._ws_url = ws_url
        self._target_id = target_id
        self._seq = 0
        self._ws = None
        self._js_errors: list[str] = []
        self._run(self._connect())

    def _run(self, coro):
        return self._browser._loop.run_until_complete(coro)

    async def _connect(self):
        self._ws = await websockets.connect(self._ws_url, max_size=16 * 1024 * 1024)
        await self._send('Page.enable')
        await self._send('Runtime.enable')
        await self._send('Page.bringToFront')
        try:
            await self._send('Emulation.setFocusEmulationEnabled', {'enabled': True})
        except Exception:
            pass
        await self._send('Emulation.setDeviceMetricsOverride', {
            'width': 1280,
            'height': 720,
            'deviceScaleFactor': 1,
            'mobile': False,
        })

    async def _send(self, method: str, params: dict | None = None) -> dict:
        self._seq += 1
        req_id = self._seq
        await self._ws.send(json.dumps({'id': req_id, 'method': method, 'params': params or {}}))
        while True:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=20.0)
            msg = json.loads(raw)
            if msg.get('method') == 'Runtime.exceptionThrown':
                details = msg.get('params', {}).get('exceptionDetails', {})
                self._js_errors.append(str(details.get('exception', {}).get('description') or details.get('text') or details))
            if msg.get('id') == req_id:
                if 'error' in msg:
                    raise RuntimeError(f'CDP {method} failed: {msg["error"]}')
                return msg.get('result') or {}

    def cmd(self, method: str, params: dict | None = None) -> dict:
        return self._run(self._send(method, params))

    def eval(self, expr: str, *, await_promise: bool = True) -> Any:
        res = self.cmd('Runtime.evaluate', {
            'expression': expr,
            'returnByValue': True,
            'awaitPromise': await_promise,
        })
        if 'exceptionDetails' in res:
            details = res['exceptionDetails']
            desc = details.get('exception', {}).get('description') or details.get('text') or str(details)
            raise AssertionError(f'JS evaluation error: {desc}')
        return res.get('result', {}).get('value')

    def goto(self, url: str) -> None:
        self.cmd('Page.navigate', {'url': url})
        self.wait_for('window.__benchReady === true', timeout=15.0)

    def reload(self) -> None:
        self.cmd('Page.reload', {'ignoreCache': True})
        self.wait_for('window.__benchReady === true', timeout=15.0)

    def set_viewport(self, width: int, height: int, scale: float = 1.0) -> None:
        self.cmd('Emulation.setDeviceMetricsOverride', {
            'width': width,
            'height': height,
            'deviceScaleFactor': scale,
            'mobile': False,
        })

    def set_reduced_motion(self, enabled: bool) -> None:
        self.cmd('Emulation.setEmulatedMedia', {
            'features': [{'name': 'prefers-reduced-motion', 'value': 'reduce' if enabled else 'no-preference'}],
        })

    def press_key(self, key: str) -> None:
        vk_map = {'Escape': 27, 'Enter': 13, 'Tab': 9, 'ArrowDown': 40, 'ArrowUp': 38, ' ': 32}
        code_map = {'Escape': 'Escape', 'Enter': 'Enter', 'Tab': 'Tab', 'ArrowDown': 'ArrowDown', 'ArrowUp': 'ArrowUp', ' ': 'Space'}
        vk = vk_map.get(key, 0)
        code = code_map.get(key, key)
        self.cmd('Input.dispatchKeyEvent', {
            'type': 'keyDown', 'key': key, 'code': code,
            'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk,
        })
        self.cmd('Input.dispatchKeyEvent', {
            'type': 'keyUp', 'key': key, 'code': code,
            'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk,
        })

    def wait_for(self, js_condition: str, *, timeout: float = 10.0, poll: float = 0.05) -> Any:
        deadline = time.monotonic() + timeout
        last_val = None
        while time.monotonic() < deadline:
            try:
                last_val = self.eval(f'Boolean({js_condition})', await_promise=False)
                if last_val:
                    return True
            except Exception:
                pass
            time.sleep(poll)
        raise AssertionError(
            f'Timed out waiting for JS condition: {js_condition} (last={last_val!r}, js_errors={self._js_errors!r})'
        )

    def close(self) -> None:
        try:
            self.cmd('Page.navigate', {'url': 'about:blank'})
            time.sleep(0.08)
        except Exception:
            pass
        try:
            if self._ws is not None:
                self._run(self._ws.close())
        except Exception:
            pass
        try:
            self._browser._close_target(self._target_id)
        except Exception:
            pass


class _HeadlessBrowser:
    """Single headless Edge/Chrome process reused across E2E tests with isolated tabs."""

    def __init__(self):
        self._exe = _find_browser()
        self._port = _free_port()
        self._tmp = tempfile.TemporaryDirectory(prefix='bench-b08-cdp-')
        self._loop = asyncio.new_event_loop()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._proc = subprocess.Popen(
            [
                self._exe,
                '--headless=new',
                '--disable-gpu',
                '--disable-extensions',
                '--no-first-run',
                '--no-default-browser-check',
                '--disable-background-networking',
                f'--user-data-dir={self._tmp.name}',
                f'--remote-debugging-port={self._port}',
                'about:blank',
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                with self._opener.open(f'http://127.0.0.1:{self._port}/json/version', timeout=1) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.1)
        self.close()
        raise RuntimeError('Headless Edge/Chrome CDP failed to start')

    def new_page(self) -> _CDPPage:
        req = urllib.request.Request(f'http://127.0.0.1:{self._port}/json/new?about:blank', method='PUT')
        with self._opener.open(req, timeout=5) as r:
            info = json.loads(r.read().decode('utf-8'))
        return _CDPPage(self, info['webSocketDebuggerUrl'], info['id'])

    def _close_target(self, target_id: str) -> None:
        try:
            with self._opener.open(f'http://127.0.0.1:{self._port}/json/close/{target_id}', timeout=3):
                pass
        except Exception:
            pass

    def close(self) -> None:
        try:
            self._proc.terminate()
            self._proc.wait(timeout=5)
        except Exception:
            try:
                self._proc.kill()
                self._proc.wait(timeout=3)
            except Exception:
                pass
        try:
            self._loop.close()
        except Exception:
            pass
        try:
            self._tmp.cleanup()
        except Exception:
            pass


@pytest.fixture(scope='module')
def browser():
    br = _HeadlessBrowser()
    try:
        yield br
    finally:
        br.close()


@pytest.fixture(scope='module')
def proto_stub():
    stub = _MultiProtocolStub().start()
    try:
        yield stub
    finally:
        stub.stop()


class _MutableLiveService:
    def __init__(self, snapshot: dict[str, Any]):
        self._snapshot = snapshot

    def set_ctx_store(self, _store):
        pass

    def sync_adapters(self, _adapters):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def refresh_once(self):
        pass

    def snapshot(self) -> dict[str, Any]:
        return deepcopy(self._snapshot)


def _dual_channel_snapshot(now: float) -> tuple[dict, dict, dict]:
    """Build a synthetic dual-channel claude (desktop + cli) + codex (cli) snapshot with
    deliberate sensitive bait strings that MUST be stripped from MonitorEventRef."""
    claude_desktop = {
        'id': 'claude:sess-desk-01',
        'agent': 'claude',
        'channel': 'desktop',
        'session_id': 'sess-desk-01',
        'model': 'claude-4-sonnet',
        'declared_model': 'claude-4-sonnet',
        'effort': 'medium',
        'context_window': 200000,
        'context_window_source': 'config',
        'context_ratio': 0.25,
        'last_input_tokens': 50000,
        'running': True,
        'status': 'running',
        'title': 'Normal desktop chat',
        'cwd': '.',
        'last_event_at': now - 12,
        'turns': 3,
        'tool_calls': 2,
        'tool_errors': 0,
        'tool_failures': 0,
        'api_errors': 0,
        'live_params': {'provider': 'anthropic', 'protocol': 'anthropic'},
        'speed_series': [[now - 30 + i * 5, 68.0] for i in range(6)],
    }
    claude_cli_anomaly = {
        'id': 'claude:sess-cli-anom-02',
        'agent': 'claude',
        'channel': 'cli',
        'session_id': 'sess-cli-anom-02',
        'model': 'deepseek-v4.1-flash-1214',
        'declared_model': 'claude-4-opus',
        'effort': 'high',
        'context_window': 200000,
        'context_window_source': 'log',
        'context_ratio': 0.87,
        'last_input_tokens': 174000,
        'running': True,
        'status': 'running',
        'title': 'PRIVATE_TITLE sk-secret-bait-99999999 alice@secret.test',
        'cwd': 'C:\\' + 'Users\\SecretUser\\private-repo',
        'path': 'C:\\' + 'Users\\SecretUser\\private-repo\\rollout.jsonl',
        'last_error': 'Traceback: Bearer secret-token-99999 at /Users/secret/app.py',
        'last_event_at': now - 4,
        'turns': 9,
        'tool_calls': 14,
        'tool_errors': 3,
        'tool_failures': 3,
        'api_errors': 1,
        'live_params': {'provider': 'relay-alpha', 'protocol': 'openai'},
        'speed_series': [[now - 60 + i * 5, v] for i, v in enumerate([98, 95, 92, 70, 50, 38, 30, 26])],
    }
    codex_cli = {
        'id': 'codex:sess-codex-03',
        'agent': 'codex',
        'channel': 'cli',
        'session_id': 'sess-codex-03',
        'model': 'gpt-6.3-astra',
        'declared_model': 'gpt-6.3-astra',
        'effort': 'high',
        'context_window': 200000,
        'context_window_source': 'log',
        'context_ratio': 0.30,
        'last_input_tokens': 60000,
        'running': True,
        'status': 'running',
        'title': 'Codex session',
        'cwd': '.',
        'last_event_at': now - 8,
        'turns': 4,
        'tool_calls': 4,
        'tool_errors': 0,
        'tool_failures': 0,
        'api_errors': 0,
        'live_params': {'provider': 'openai', 'protocol': 'responses'},
        'speed_series': [[now - 30 + i * 5, 82.0] for i in range(6)],
    }
    live_snap = {
        'generated_at': now,
        'sources': [
            {'key': 'claude', 'label': 'Claude', 'running': True, 'runtime_channel': 'cli', 'desktop_running': True, 'cli_running': True},
            {'key': 'codex', 'label': 'Codex', 'running': True, 'runtime_channel': 'cli', 'cli_running': True},
        ],
        'agents': [claude_desktop, claude_cli_anomaly, codex_cli],
        'events': [],
        'totals': {},
    }
    models_map = {
        'claude': {'agent': 'claude', 'default_model': 'claude-4-opus', 'provider': 'relay-alpha', 'protocol': 'openai'},
        'codex': {'agent': 'codex', 'default_model': 'gpt-6.3-astra', 'provider': 'openai', 'protocol': 'responses'},
    }
    icons_map = {
        'claude': {'label': 'Claude', 'aliases': ['claude-code'], 'desktop': True, 'cli': True, 'desktopLogo': None, 'cliLogo': None},
        'codex': {'label': 'Codex', 'aliases': ['codex-cli'], 'desktop': False, 'cli': True, 'desktopLogo': None, 'cliLogo': None},
    }
    return live_snap, models_map, icons_map


def _start_isolated_live_backend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stub: _MultiProtocolStub,
    *,
    live_snap: dict | None = None,
    models_map: dict | None = None,
    icons_map: dict | None = None,
    seed_providers: bool = True,
) -> tuple[_LiveBackendServer, _MutableLiveService, dict[str, dict]]:
    """Create a fully isolated live-mode BenchBackendState without touching real host files or keychain."""
    import agent_registry as AR
    import bench_core as BC
    import live_agents as LA

    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'bench-home'))
    monkeypatch.setattr(providers, 'STORE_PATH', tmp_path / 'providers.json')
    mem_vault: dict[str, str] = {}
    monkeypatch.setattr(providers, '_vault_read', lambda slot: mem_vault.get(slot, ''))
    monkeypatch.setattr(providers, '_vault_write', lambda slot, secret: mem_vault.__setitem__(slot, secret))
    monkeypatch.setattr(providers, '_vault_delete', lambda slot: mem_vault.pop(slot, None))
    monkeypatch.setattr(AR, 'refresh_registry', lambda scan_host=True, **kw: {})
    monkeypatch.setattr(BS.agent_icons, 'detect', lambda *a, **kw: {})
    monkeypatch.setattr(BC, 'model_snapshot', lambda a, with_hash=False: {'agent': a})

    now = time.time()
    if live_snap is None or models_map is None or icons_map is None:
        live_snap, models_map, icons_map = _dual_channel_snapshot(now)

    live_service = _MutableLiveService(live_snap)
    monkeypatch.setattr(LA, 'LiveAgentService', lambda *a, **kw: live_service)

    saved: dict[str, dict] = {}
    if seed_providers:
        p_alpha = providers.custom_settings(
            {'action': 'save', 'name': 'Relay Alpha', 'endpoint': f'{stub.base_url}/openai/v1'},
            live=True,
        )['profile']
        p_beta = providers.custom_settings(
            {'action': 'save', 'name': 'Relay Beta', 'endpoint': f'{stub.base_url}/responses/v1'},
            live=True,
        )['profile']
        p_anth = providers.custom_settings(
            {'action': 'save', 'name': 'Relay Anthropic', 'endpoint': f'{stub.base_url}/anthropic/v1'},
            live=True,
        )['profile']
        p_gem = providers.custom_settings(
            {'action': 'save', 'name': 'Relay Gemini', 'endpoint': f'{stub.base_url}/gemini/v1beta'},
            live=True,
        )['profile']
        providers.custom_settings({'action': 'select', 'id': p_alpha['id']}, live=True)
        saved = {'alpha': p_alpha, 'beta': p_beta, 'anthropic': p_anth, 'gemini': p_gem}

    state = BS.BenchBackendState(
        use_live_host=True,
        installed=False,
        initial_season='winter',
        initial_weather='snowy',
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=False,
        is_smoke=False,
        live_home=tmp_path / 'bench-home',
    )
    state.models = deepcopy(models_map)
    state.icons.entries = deepcopy(icons_map)
    # Neutralize startup update check so E2E makes zero external HTTP calls
    state.allow_update_check = False
    monkeypatch.setattr(BS.installer_support, 'check_for_updates', lambda **kw: {'ok': False, 'offline': True})

    srv = _LiveBackendServer(state).start()
    return srv, live_service, saved


# ===========================================================================
# 1. Chain 1 (Decisions 1A / 2A / 3A): Monitor anomaly -> passive -> disambig
#    -> TTL/target_missing -> return anchor -> report follow-ups never disambig
# ===========================================================================

def test_e2e_monitor_handoff_passive_disambig_ttl_and_return_anchor(browser, proto_stub, tmp_path, monkeypatch):
    proto_stub.reset_counters()
    srv, live_service, saved = _start_isolated_live_backend(tmp_path, monkeypatch, proto_stub)
    page = browser.new_page()
    try:
        page.goto(srv.base_url + '/')

        # Select claude source & the CLI anomalous session on Monitor page
        page.eval("""
          (() => {
            const btn = [...document.querySelectorAll('#monitor-source-rail button')]
              .find(b => b.dataset.source === 'claude' || b.textContent.toLowerCase().includes('claude'));
            if (btn) btn.click();
          })()
        """)
        page.wait_for("document.querySelectorAll('#session-select option').length >= 1")
        # Pick the anomalous CLI session (declared claude-4-opus vs observed deepseek-v4.1-flash-1214)
        page.eval("""
          (() => {
            const sel = document.getElementById('session-select');
            const opt = [...sel.options].find(o => o.value.includes('cli-anom') || o.textContent.includes('PRIVATE_TITLE'));
            if (opt && sel.value !== opt.value) {
              sel.value = opt.value;
              sel.dispatchEvent(new Event('change', { bubbles: true }));
            }
          })()
        """)
        page.wait_for("document.getElementById('btn-health-goto-fp') !== null")

        # Set a measurable scroll position on #page-monitor before jumping
        page.eval("""
          (() => {
            const p = document.getElementById('page-monitor');
            p.style.overflowY = 'auto';
            p.scrollTop = 120;
            document.getElementById('btn-health-goto-fp').focus();
            document.getElementById('btn-health-goto-fp').click();
          })()
        """)

        # Decision 1A: lands on fingerprint page -> #sa-passive, event banner visible, claude:cli highlighted
        page.wait_for("document.body.dataset.activePage === 'fingerprint'")
        page.wait_for("document.getElementById('sa-passive').hidden === false")
        page.wait_for("document.getElementById('sa-event-banner').hidden === false")

        handoff_state = page.eval("""
          (() => {
            const st = window.BenchFingerprintState.getState();
            const banner = document.getElementById('sa-event-banner').textContent;
            const detail = document.getElementById('fp-detail-panel').textContent;
            const selectedRow = document.querySelector('#fp-l0-tbody tr[data-selected="true"]')?.dataset?.fpRow || '';
            const allRows = [...document.querySelectorAll('#fp-l0-tbody tr[data-fp-row]')].map(r => r.dataset.fpRow);
            return {
              eventRef: st.activeEvent?.eventRef || null,
              status: st.activeEvent?.resolution?.status || null,
              selectedPassiveRowKey: st.selectedPassiveRowKey,
              selectedRow,
              allRows,
              banner,
              detail,
            };
          })()
        """)

        ev_ref = handoff_state['eventRef']
        assert ev_ref and ev_ref['schema'] == 'bench-event-ref-1'
        assert ev_ref['eventId'].startswith('evt-')
        assert ev_ref['agentKey'] == 'claude'
        assert ev_ref['channelHint'] == 'cli'
        assert handoff_state['selectedRow'] == 'claude:cli', handoff_state
        assert 'claude:desktop' in handoff_state['allRows'] and 'claude:cli' in handoff_state['allRows']
        assert '观察到什么' in handoff_state['detail']
        assert '对照来自哪里' in handoff_state['detail']
        assert '还缺什么' in handoff_state['detail']

        # Zero sensitive bait leaked into MonitorEventRef, DOM, sessionStorage, or SQLite
        dump = json.dumps(handoff_state, ensure_ascii=False)
        for bait in ('sk-secret-bait', 'SecretUser', 'private-repo', 'alice@secret.test', 'PRIVATE_TITLE', 'secret-token-99999', 'sess-cli-anom-02'):
            assert bait not in dump, f'Sensitive bait leaked: {bait}'
        assert len(proto_stub.inference_calls) == 0

        # Filter hides target row -> MUST NOT silently jump to row 0 (claude:desktop)
        page.eval("""
          (() => {
            const inp = document.getElementById('fp-search-input');
            inp.value = 'Desktop';
            inp.dispatchEvent(new Event('input', { bubbles: true }));
          })()
        """)
        hidden_check = page.eval("""
          (() => ({
            selectedRow: document.querySelector('#fp-l0-tbody tr[data-selected="true"]')?.dataset?.fpRow || '',
            hintHidden: document.getElementById('fp-passive-filter-hint')?.hidden,
            hintText: document.getElementById('fp-passive-filter-hint')?.textContent || '',
            hasClearBtn: Boolean(document.getElementById('fp-clear-passive-filter')),
          }))()
        """)
        assert hidden_check['selectedRow'] != 'claude:desktop', hidden_check
        assert hidden_check['hintHidden'] is False and hidden_check['hasClearBtn'] is True and '筛选条件隐藏' in hidden_check['hintText']

        # Clear filter button restores exact claude:cli selection
        page.eval("document.getElementById('fp-clear-passive-filter').click()")
        assert page.eval("document.querySelector('#fp-l0-tbody tr[data-selected=\"true\"]')?.dataset?.fpRow") == 'claude:cli'

        # Return to Monitor restores original page, source, and anchor
        page.eval("document.querySelector('[data-act=\"return-monitor\"]').click()")
        page.wait_for("document.body.dataset.activePage === 'monitor'")
        ret_info = page.eval("""
          (() => ({
            page: document.body.dataset.activePage,
            activeSource: document.querySelector('#monitor-source-rail button[aria-selected="true"]')?.dataset?.source || '',
          }))()
        """)
        assert ret_info['page'] == 'monitor'

        # Re-enter fingerprint from monitor -> confirm target -> Decision 2A inline disambig bar
        page.eval("document.getElementById('btn-health-goto-fp').click()")
        page.wait_for("document.body.dataset.activePage === 'fingerprint' && document.getElementById('sa-passive').hidden === false")
        page.eval("document.querySelector('[data-act=\"event-confirm-detect\"]').click()")
        page.wait_for("document.getElementById('sa-detect').hidden === false && document.getElementById('sa-disambig-bar').hidden === false")

        disambig_before = page.eval("""
          (() => ({
            startDisabled: document.getElementById('sa-start').disabled,
            disambigText: document.getElementById('sa-disambig-bar').textContent,
            hasAlpha: Boolean(document.querySelector('[data-disambig-provider="' + """ + json.dumps(saved['alpha']['id']) + """ + '"]')),
          }))()
        """)
        assert disambig_before['startDisabled'] is True
        assert disambig_before['hasAlpha'] is True
        assert len(proto_stub.inference_calls) == 0

        # Explicitly pick Relay Alpha -> shows reference_only banner, computes plan (still 0 inference!)
        page.eval(f"""document.querySelector('[data-disambig-provider="{saved['alpha']['id']}"]').click()""")
        page.wait_for("document.getElementById('sa-start').disabled === false")
        after_pick = page.eval("""
          (() => ({
            refOnly: Boolean(document.querySelector('.sa-ref-only-banner')),
            costText: document.getElementById('sa-cost').textContent,
            costAccent: document.querySelector('#sa-cost .sa-cost-accent')?.textContent || '',
            costStatus: document.querySelector('#sa-cost .sa-cost-accent')?.dataset?.costStatus || '',
          }))()
        """)
        assert after_pick['refOnly'] is True
        assert after_pick['costStatus'] == 'unknown_price'
        assert '费用未知' in after_pick['costAccent']
        assert '免费' not in after_pick['costAccent'] and '0 元' not in after_pick['costAccent']
        assert len(proto_stub.inference_calls) == 0

        # Decision 3A: target_missing when session ends within TTL -> keeps non-sensitive summary
        live_service._snapshot['agents'] = [
            a for a in live_service._snapshot['agents'] if a['session_id'] != 'sess-cli-anom-02'
        ]
        page.eval("window.BenchService.onReconnect()")
        page.wait_for("window.BenchFingerprintState.getState().activeEvent?.resolution?.status === 'target_missing'")
        tm_banner = page.eval("document.getElementById('sa-event-banner').textContent")
        assert '原会话已结束' in tm_banner and 'deepseek-v4.1-flash-1214' in tm_banner

        # Decision 3A: backend restart (clear _event_refs & rotate boot nonce) -> resolve returns expired
        # AND preserves sanitized observation summary via fallbackEventRef!
        with srv.state._lock:
            srv.state._event_refs.clear()
            srv.state._event_boot_nonce = os.urandom(32)
        page.eval("window.BenchService.onReconnect()")
        page.wait_for("window.BenchFingerprintState.getState().activeEvent?.resolution?.status === 'expired'")
        exp_banner = page.eval("document.getElementById('sa-event-banner').textContent")
        assert '过期' in exp_banner and 'deepseek-v4.1-flash-1214' in exp_banner

        # Decision 2A negative control: report follow-ups (missing/anomalies/version/routing/repeat)
        # MUST NEVER open .sa-disambig-bar!
        alpha = saved['alpha']
        follow_req = {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick',
            'identity': True, 'routing': False, 'reasoning': False, 'maxRequests': 3, 'concurrency': 1,
        }
        fps, fp_data = srv.api_post('/api/fingerprint/service/plan', follow_req)
        assert fps == 200
        frs, fr_data = srv.api_post('/api/fingerprint/service/run', {
            **follow_req, 'planId': fp_data['plan']['planId'],
            'authorization': fp_data['authorization'], 'accept': True,
        })
        assert frs == 200
        rid = fr_data['report']['evidence']['id']
        # Load the report into workbench via History -> View report, then test follow-up actions
        page.eval("document.querySelector('[data-act=\"event-clear\"]')?.click()")
        page.eval("document.querySelector('#sa-view-tabs [data-view=\"history\"]').click()")
        page.wait_for(f"document.querySelector('[data-act=\"read\"][data-id=\"{rid}\"]') !== null")
        page.eval(f"document.querySelector('[data-act=\"read\"][data-id=\"{rid}\"]').click()")
        page.wait_for("document.getElementById('sa-dialog').open === true")

        intents = page.eval("""
          [...document.querySelectorAll('#sa-dialog [data-act="retest"]')].map(b => b.dataset.intent)
        """)
        assert 'repeat' in intents and 'missing' in intents
        # Trigger repeat -> opens confirm dialog directly, disambig bar stays hidden!
        page.eval("document.querySelector('#sa-dialog [data-act=\"retest\"][data-intent=\"repeat\"]').click()")
        page.wait_for("document.getElementById('sa-dialog').dataset.panel === 'confirm'")
        assert page.eval("document.getElementById('sa-disambig-bar').hidden") is True
        page.eval("document.querySelector('#sa-dialog-foot [data-act=\"close\"]').click()")

        # Trigger missing (underfunded maxRequests=3 -> opens budget-edit, NOT disambig bar!)
        page.eval(f"document.querySelector('[data-act=\"read\"][data-id=\"{rid}\"]').click()")
        page.wait_for("document.getElementById('sa-dialog').open === true")
        page.eval("document.querySelector('#sa-dialog [data-act=\"retest\"][data-intent=\"missing\"]').click()")
        page.wait_for("['budget-edit','confirm'].includes(document.getElementById('sa-dialog').dataset.panel)")
        assert page.eval("document.getElementById('sa-disambig-bar').hidden") is True
        page.eval("document.querySelector('#sa-dialog-foot [data-act=\"close\"]').click()")
    finally:
        page.close()
        srv.stop()


# ===========================================================================
# 2. Chain 2A (T04): All 5 plan invalidation triggers -> real HTTP 422 + planDiff
#    + 0 outbound inference + in-place dialog refresh & repreview-confirm
# ===========================================================================

def test_e2e_plan_invalidation_all_five_triggers_and_in_place_repreview(browser, proto_stub, tmp_path, monkeypatch):
    proto_stub.reset_counters()
    srv, _, saved = _start_isolated_live_backend(tmp_path, monkeypatch, proto_stub)
    page = browser.new_page()
    try:
        alpha = saved['alpha']

        # (1) Catalog refresh invalidation + catalogCounter separation (0 inference!)
        st1, plan1 = srv.api_post('/api/fingerprint/service/plan', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': 'gpt-6.3-astra', 'preset': 'quick',
            'identity': False, 'media': True,
        })
        assert st1 == 200
        before_cat = plan1['catalogCounter']['sessionCatalogRequests']

        # First /models refresh populates catalog -> changes metadata -> invalidates old authorization!
        proto_stub.models_payload = [
            {'id': 'gpt-6.3-astra', 'context_length': 200000, 'input_modalities': ['text', 'image']},
        ]
        ms, mres = srv.api_post('/api/fingerprint/models', {
            'providerId': alpha['id'], 'providerRevision': alpha['revision'], 'protocol': 'openai',
        })
        assert ms == 200 and mres['inference'] == 0
        assert len(proto_stub.inference_calls) == 0

        rc1, rb1 = srv.api_post('/api/fingerprint/service/run', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': 'gpt-6.3-astra', 'preset': 'quick',
            'identity': False, 'media': True,
            'planId': plan1['plan']['planId'], 'authorization': plan1['authorization'], 'accept': True,
        })
        assert rc1 == 422 and rb1['code'] == 'authorization_invalidated'
        assert rb1['planDiff']['changed'] is True
        assert 'catalog_changed' in rb1.get('reasonCodes', [])
        assert len(proto_stub.inference_calls) == 0

        # Fresh plan reflects incremented catalogCounter and catalogInferenceRequests == 0
        st2, plan2 = srv.api_post('/api/fingerprint/service/plan', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': 'gpt-6.3-astra', 'preset': 'quick',
            'identity': False, 'media': True, 'previousPlanId': plan1['plan']['planId'],
        })
        assert st2 == 200
        assert plan2['catalogCounter']['sessionCatalogRequests'] == before_cat + 1
        assert plan2['catalogCounter']['catalogInferenceRequests'] == 0

        # (2) Profile override invalidation -> 422 + profile_changed, 0 inference
        ov_st, ov_body = srv.api_post('/api/fingerprint/profiles/override', {
            'profileId': 'gpt-6.3-astra',
            'disabledProbes': ['audio'],
        })
        assert ov_st == 200, ov_body
        rc2, rb2 = srv.api_post('/api/fingerprint/service/run', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': 'gpt-6.3-astra', 'preset': 'quick',
            'identity': False, 'media': True,
            'planId': plan2['plan']['planId'], 'authorization': plan2['authorization'], 'accept': True,
        })
        assert rc2 == 422 and rb2['code'] == 'authorization_invalidated'
        assert 'profile_changed' in rb2.get('reasonCodes', [])
        assert len(proto_stub.inference_calls) == 0

        # (3) Reference bank update + rollback invalidation -> 422 + reference_changed, 0 inference
        st3, plan3 = srv.api_post('/api/fingerprint/service/plan', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick', 'identity': False, 'reasoning': True,
        })
        assert st3 == 200
        monkeypatch.setattr(
            srv.state.model_identifier, 'update_dubias_bank',
            lambda **kw: {'updated': True, 'version': 'stub-bank-v2'},
        )
        monkeypatch.setattr(
            srv.state.model_identifier, 'rollback_dubias_bank',
            lambda: {'rolledBack': True, 'version': 'stub-bank-v1'},
        )
        bu_st, _ = srv.api_post('/api/fingerprint/bank/update', {})
        assert bu_st == 200
        rc3, rb3 = srv.api_post('/api/fingerprint/service/run', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick', 'identity': False, 'reasoning': True,
            'planId': plan3['plan']['planId'], 'authorization': plan3['authorization'], 'accept': True,
        })
        assert rc3 == 422 and rb3['code'] == 'authorization_invalidated'
        assert 'reference_changed' in rb3.get('reasonCodes', [])
        assert len(proto_stub.inference_calls) == 0

        st3b, plan3b = srv.api_post('/api/fingerprint/service/plan', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick', 'identity': False, 'reasoning': True,
        })
        assert st3b == 200
        br_st, _ = srv.api_post('/api/fingerprint/bank/rollback', {})
        assert br_st == 200
        rc3b, rb3b = srv.api_post('/api/fingerprint/service/run', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick', 'identity': False, 'reasoning': True,
            'planId': plan3b['plan']['planId'], 'authorization': plan3b['authorization'], 'accept': True,
        })
        assert rc3b == 422 and rb3b['code'] == 'authorization_invalidated'
        assert 'reference_changed' in rb3b.get('reasonCodes', [])
        assert len(proto_stub.inference_calls) == 0

        # (4) Budget adjustment drift -> 422 + plan_drifted + budget_changed, 0 inference
        st4, plan4 = srv.api_post('/api/fingerprint/service/plan', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick',
            'identity': False, 'reasoning': True, 'maxRequests': 3,
        })
        assert st4 == 200
        rc4, rb4 = srv.api_post('/api/fingerprint/service/run', {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick',
            'identity': False, 'reasoning': True, 'maxRequests': 2,
            'planId': plan4['plan']['planId'], 'authorization': plan4['authorization'], 'accept': True,
        })
        assert rc4 == 422 and rb4['code'] == 'plan_drifted'
        assert 'budget_changed' in rb4.get('reasonCodes', [])
        assert len(proto_stub.inference_calls) == 0

        # (5) Real browser UI: confirm dialog open -> provider edited (revision rotated) ->
        # clicking「确认并开始」hits 422 + planDiff, 0 outbound, refreshes dialog in-place,
        # then「重新预览并确认」refreshes providerRevision cleanly!
        page.goto(srv.base_url + '/')
        page.eval("document.querySelector('[data-page=\"fingerprint\"]').click()")
        page.wait_for("document.body.dataset.activePage === 'fingerprint'")
        page.eval(f"""
          (() => {{
            const mi = document.getElementById('fp-id-model');
            mi.value = {json.dumps(MODEL)};
            mi.dispatchEvent(new Event('input', {{ bubbles: true }}));
          }})()
        """)
        page.wait_for("document.getElementById('sa-start').disabled === false")
        assert len(proto_stub.inference_calls) == 0

        # Open confirm dialog
        page.eval("document.getElementById('sa-start').click()")
        page.wait_for("document.getElementById('sa-dialog').open === true && document.getElementById('sa-dialog').dataset.panel === 'confirm'")
        assert len(proto_stub.inference_calls) == 0

        # Rotate provider key while dialog is open -> invalidates authorization & bumps providerRevision!
        edit_st, edit_body = srv.api_post('/api/fingerprint/custom', {
            'action': 'save', 'id': alpha['id'], 'name': 'Relay Alpha',
            'endpoint': f'{proto_stub.base_url}/openai/v1', 'apiKey': 'sk-rotated-local-123',
        })
        assert edit_st == 200 and edit_body['profile']['revision'] != alpha['revision']

        # Click「确认并开始」with stale grant -> 0 inference sent, dialog stays open & refreshes in-place!
        page.eval("document.querySelector('#sa-dialog-foot [data-act=\"approve\"]').click()")
        page.wait_for("document.querySelector('#sa-dialog-foot [data-act=\"repreview-confirm\"]') !== null")
        assert len(proto_stub.inference_calls) == 0
        stale_dialog = page.eval("""
          (() => ({
            open: document.getElementById('sa-dialog').open,
            title: document.getElementById('sa-panel-title').textContent,
            body: document.getElementById('sa-dialog-body').textContent,
          }))()
        """)
        assert stale_dialog['open'] is True
        assert '失效' in stale_dialog['title'] and '服务商' in stale_dialog['body']

        # Click「重新预览并确认」-> refreshes providerRevision and restores fresh confirm dialog (still 0 inference!)
        page.eval("document.querySelector('#sa-dialog-foot [data-act=\"repreview-confirm\"]').click()")
        page.wait_for("document.querySelector('#sa-dialog-foot [data-act=\"approve\"]') !== null")
        assert len(proto_stub.inference_calls) == 0
        page.eval("document.querySelector('#sa-dialog-foot [data-act=\"close\"]').click()")
    finally:
        page.close()
        srv.stop()


# ===========================================================================
# 3. Chain 2B (T04 / T05): Multi-protocol HTTP (4 protocols + 429 retry),
#    fake CLI, desktop manual bundle, duplicate_submit (incl. rootId), cancel
# ===========================================================================

def test_e2e_multi_protocol_cli_desktop_duplicate_submit_and_cancel_accounting(
    browser, proto_stub, tmp_path, monkeypatch
):
    proto_stub.reset_counters()
    srv, _, saved = _start_isolated_live_backend(tmp_path, monkeypatch, proto_stub)
    page = browser.new_page()
    try:
        # 1) All 4 HTTP protocols (OpenAI Chat, OpenAI Responses, Anthropic Messages, Gemini Native)
        #    plus transient 429 retry budget conservation & unknown_price (never free/0元)
        protocol_cases = [
            ('openai', saved['alpha'], '/chat/completions', 0),
            ('responses', saved['beta'], '/responses', 1),  # 1 transient 429 + 1 retry
            ('anthropic', saved['anthropic'], '/messages', 0),
            ('gemini', saved['gemini'], ':generateContent', 0),
        ]
        for proto, prof, expected_suffix, fail_n in protocol_cases:
            proto_stub.reset_counters()
            proto_stub.fail_first_n = fail_n
            proto_stub.fail_status = 429
            plan_body = {
                'mode': 'http', 'providerId': prof['id'], 'providerRevision': prof['revision'],
                'protocol': proto, 'model': MODEL, 'preset': 'quick',
                'identity': False, 'reasoning': True, 'maxRequests': 2, 'concurrency': 1,
                'retries': 1 if fail_n else 0,
            }
            ps, pdata = srv.api_post('/api/fingerprint/service/plan', plan_body)
            assert ps == 200, (proto, pdata)
            assert pdata['costMeta']['status'] == 'unknown_price'
            assert pdata['costMeta']['priceKnown'] is False
            assert '免费' not in pdata['costMeta']['label'] and '0 元' not in pdata['costMeta']['label']

            rs, rdata = srv.api_post('/api/fingerprint/service/run', {
                **plan_body, 'planId': pdata['plan']['planId'],
                'authorization': pdata['authorization'], 'accept': True,
            })
            assert rs == 200, (proto, rdata)
            doc = rdata['report']
            receipt = rdata['receipt']
            assert FV.verify(doc)['L2'] is True
            assert receipt['costStatus'] == 'unknown_price'
            assert receipt['dispatched'] <= plan_body['maxRequests']
            assert any(c['path'].endswith(expected_suffix) for c in proto_stub.inference_calls), (proto, proto_stub.inference_calls)
            if fail_n:
                assert receipt['retries'] <= 1
                assert len(proto_stub.inference_calls) <= plan_body['maxRequests']

        # 2) Simulated fake CLI child process (real isolated batch script, zero real agent CLI) -> host_unobservable, never free
        import types
        import bench_core as BC
        fake_cli = tmp_path / 'fake_codex.cmd'
        fake_cli.write_text('@echo off\r\necho OK\r\n', encoding='ascii')
        monkeypatch.setattr(PB, '_resolve_cli_exe', lambda agent: str(fake_cli))
        monkeypatch.setattr(
            BC, 'resolve_agent_invocation',
            lambda *a, **kw: types.SimpleNamespace(argv_prefix=[str(fake_cli)], failure_code=''),
        )
        cli_req = {
            'mode': 'cli', 'cliAgent': 'codex', 'model': MODEL, 'preset': 'quick',
            'identity': False, 'reasoning': True, 'maxRequests': 1, 'concurrency': 1,
        }
        cps, cpdata = srv.api_post('/api/fingerprint/service/plan', cli_req)
        assert cps == 200
        assert cpdata['costMeta']['status'] == 'host_unobservable'
        assert '免费' not in cpdata['costMeta']['label'] and '0 元' not in cpdata['costMeta']['label']
        crs, crdata = srv.api_post('/api/fingerprint/service/run', {
            **cli_req, 'planId': cpdata['plan']['planId'],
            'authorization': cpdata['authorization'], 'accept': True,
        })
        assert crs == 200
        assert crdata['receipt']['costStatus'] == 'host_unobservable'
        assert crdata['receipt']['cliProviderRequestsUnknown'] is True
        assert crdata['report']['evidence']['ledger']['cliLaunches'] == 1
        assert FV.verify(crdata['report'])['L2'] is True

        # 3) Desktop manual answer bundle end-to-end (0 outbound HTTP requests!)
        proto_stub.reset_counters()
        desk_req = {
            'mode': 'desktop', 'client': 'codex', 'model': 'gpt-6.3-astra', 'preset': 'standard',
            'identity': False, 'media': True, 'context': True,
            'selectedProbes': ['image', 'audio'], 'selectedPollution': ['c5_canary'],
        }
        dps, dpdata = srv.api_post('/api/fingerprint/service/plan', desk_req)
        assert dps == 200 and dpdata['costMeta']['status'] == 'local_free'
        drs, drdata = srv.api_post('/api/fingerprint/service/run', {
            **desk_req, 'planId': dpdata['plan']['planId'], 'authorization': dpdata['authorization'],
        })
        assert drs == 200 and 'guide' in drdata and len(proto_stub.inference_calls) == 0
        g_state = drdata['guide']
        guide_obj = srv.state._service_guides[g_state['sessionCode']]
        ans = guide_obj.pack['answerKey']
        base_g = {k: g_state[k] for k in ('sessionCode', 'client', 'model', 'objectId', 'revision', 'packId')}
        gs1, gres1 = srv.api_post('/api/fingerprint/service/guide', {
            **base_g, 'action': 'submit', 'kind': 'media',
            'text': json.dumps({'image': ans['image'], 'audio': ans['audio'], 'c5_ack': 'OK'}),
        })
        assert gs1 == 200 and gres1['guide']['bundles']['c5']['writeConfirmed'] is True
        base_g['revision'] = gres1['guide']['revision']
        gs2, gres2 = srv.api_post('/api/fingerprint/service/guide', {
            **base_g, 'action': 'submit', 'kind': 'c5_canary', 'text': 'NONE',
        })
        assert gs2 == 200 and gres2['guide']['bundles']['c5']['displayState'] == 'clean'
        base_g['revision'] = gres2['guide']['revision']
        gs3, gres3 = srv.api_post('/api/fingerprint/service/guide', {**base_g, 'action': 'report'})
        assert gs3 == 200 and FV.verify(gres3['report'])['L2'] is True
        gs4, gres4 = srv.api_post('/api/fingerprint/service/guide', {**base_g, 'action': 'destroy', 'confirm': True})
        assert gs4 == 200 and gres4['destroyed'] is True
        assert len(proto_stub.inference_calls) == 0

        # 4) Concurrent/duplicate submit (HTTP 409 duplicate_submit) + supplement rootId readback in real browser!
        proto_stub.reset_counters()
        alpha = saved['alpha']
        root_req = {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick',
            'identity': False, 'reasoning': True, 'maxRequests': 1, 'concurrency': 1,
        }
        _, rp = srv.api_post('/api/fingerprint/service/plan', root_req)
        attempt_1 = 'e2e-attempt-root-001'
        r_ok_st, r_ok = srv.api_post('/api/fingerprint/service/run', {
            **root_req, 'planId': rp['plan']['planId'], 'authorization': rp['authorization'],
            'accept': True, 'clientAttemptId': attempt_1,
        })
        assert r_ok_st == 200 and len(proto_stub.inference_calls) == 1
        root_id = r_ok['report']['evidence']['id']

        # Duplicate with same clientAttemptId -> HTTP 409 duplicate_submit, 0 extra inference!
        r_dup_st, r_dup = srv.api_post('/api/fingerprint/service/run', {
            **root_req, 'planId': rp['plan']['planId'], 'authorization': rp['authorization'],
            'accept': True, 'clientAttemptId': attempt_1,
        })
        assert r_dup_st == 409 and r_dup['code'] == 'duplicate_submit'
        assert r_dup['reportId'] == root_id and r_dup['rootId'] == root_id
        assert len(proto_stub.inference_calls) == 1

        # Supplement batch duplicate_submit: returns child reportId != rootId; verify real frontend loads rootId!
        _, rec = srv.api_post('/api/fingerprint/service/recipe', {'id': root_id})
        sup_req = {**rec['parameters'], 'parentId': root_id, 'intent': 'missing', 'maxRequests': 3, 'concurrency': 1}
        sup_ps, sup_p = srv.api_post('/api/fingerprint/service/plan', sup_req)
        assert sup_ps == 200
        sup_attempt = 'e2e-attempt-sup-002'
        sup_rs, sup_r = srv.api_post('/api/fingerprint/service/run', {
            **sup_req, 'planId': sup_p['plan']['planId'], 'authorization': sup_p['authorization'],
            'accept': True, 'clientAttemptId': sup_attempt,
        })
        assert sup_rs == 200
        child_batch_id = sup_r['batch']['evidence']['id']
        assert child_batch_id != root_id
        calls_before_dup = len(proto_stub.inference_calls)

        # Replay the supplement clientAttemptId via real browser's apiPost + duplicate_submit path
        page.goto(srv.base_url + '/')
        dup_fe = page.eval(f"""
          (async () => {{
            const res = await fetch('/api/fingerprint/service/run', {{
              method: 'POST',
              headers: {{ 'Content-Type': 'application/json', 'X-Bench-Fingerprint': '1' }},
              body: JSON.stringify({json.dumps({
                  **sup_req,
                  'planId': sup_p['plan']['planId'],
                  'authorization': sup_p['authorization'],
                  'accept': True,
                  'clientAttemptId': sup_attempt,
              })}),
            }});
            const body = await res.json();
            const targetId = body.rootId || body.reportId;
            const repRes = await fetch('/api/fingerprint/service/report', {{
              method: 'POST',
              headers: {{ 'Content-Type': 'application/json', 'X-Bench-Fingerprint': '1' }},
              body: JSON.stringify({{ id: targetId }}),
            }});
            const repBody = await repRes.json();
            return {{
              status: res.status,
              code: body.code,
              reportId: body.reportId,
              rootId: body.rootId,
              loadedId: repBody.report?.evidence?.id,
              supCount: repBody.report?.supplements?.count || 0,
            }};
          }})()
        """)
        assert dup_fe['status'] == 409 and dup_fe['code'] == 'duplicate_submit'
        assert dup_fe['reportId'] == child_batch_id and dup_fe['rootId'] == root_id
        assert dup_fe['loadedId'] == root_id and dup_fe['supCount'] >= 1
        assert len(proto_stub.inference_calls) == calls_before_dup

        # 5) Cancellation stops only undispatched requests; in-flight accounting conservation holds!
        proto_stub.reset_counters()
        gate = threading.Event()
        proto_stub.block_gate = gate
        proto_stub.block_only_first = True

        cancel_req = {
            'mode': 'http', 'providerId': alpha['id'], 'providerRevision': alpha['revision'],
            'protocol': 'openai', 'model': MODEL, 'preset': 'quick',
            'identity': False, 'reasoning': True, 'rounds': 2, 'maxRequests': 6, 'concurrency': 1,
        }
        _, cp = srv.api_post('/api/fingerprint/service/plan', cancel_req)
        cancel_limit = cp['plan']['budget']['limit']
        assert cancel_limit == 6
        run_holder: dict[str, Any] = {}

        def _worker():
            st, body = srv.api_post('/api/fingerprint/service/run', {
                **cancel_req, 'planId': cp['plan']['planId'],
                'authorization': cp['authorization'], 'accept': True,
            })
            run_holder['status'] = st
            run_holder['body'] = body

        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        assert proto_stub.block_reached.wait(timeout=8.0), 'In-flight request never reached stub'

        # Cancel while request #1 is in flight
        cs, _ = srv.api_post('/api/fingerprint/cancel', {})
        assert cs == 200
        ps_mid, prog_mid = srv.api_post('/api/fingerprint/service/progress', {})
        assert ps_mid == 200 and prog_mid['progress']['active'] is True
        assert prog_mid['progress']['cancelling'] is True
        acc_mid = prog_mid['progress']['accounting']
        assert acc_mid['inFlight'] == 1 and acc_mid['dispatched'] == 1 and acc_mid['notDispatched'] == 5

        gate.set()
        th.join(timeout=10.0)
        assert run_holder['status'] == 200
        rcpt = run_holder['body']['receipt']
        assert rcpt['stop'] == 'cancelled'
        assert rcpt['dispatched'] == 1 and rcpt['inFlight'] == 0
        assert rcpt['succeeded'] + rcpt['invalid'] == rcpt['dispatched']
        assert rcpt['notDispatched'] == 5
        assert rcpt['dispatched'] + rcpt['notDispatched'] == 6
        assert len(proto_stub.inference_calls) == 1
        assert run_holder['body']['report']['result']['status'] == 'cancelled'
    finally:
        page.close()
        srv.stop()


# ===========================================================================
# 4. Chain 2C (T05): Real WS disconnect + full page reload recovery (0 auto-rerun)
# ===========================================================================

def test_e2e_ws_disconnect_and_page_reload_recovery_zero_auto_rerun(browser, proto_stub, tmp_path, monkeypatch):
    proto_stub.reset_counters()
    srv, _, saved = _start_isolated_live_backend(tmp_path, monkeypatch, proto_stub)
    alpha = saved['alpha']
    page = browser.new_page()
    try:
        # Scenario A: Start a real slow run from real browser -> reload entire page mid-flight ->
        # verify frontend attaches to live service('progress'), does NOT rerun, and loads report on finish!
        gate = threading.Event()
        proto_stub.block_gate = gate
        proto_stub.block_only_first = True

        page.goto(srv.base_url + '/')
        page.eval("document.querySelector('[data-page=\"fingerprint\"]').click()")
        page.wait_for("document.body.dataset.activePage === 'fingerprint'")
        # Configure quick reasoning-only (maxRequests=1) so releasing gate finishes immediately
        page.eval(f"""
          (() => {{
            const mi = document.getElementById('fp-id-model');
            mi.value = {json.dumps(MODEL)};
            mi.dispatchEvent(new Event('input', {{ bubbles: true }}));
            document.querySelector('[data-preset="quick"]').click();
            document.getElementById('sa-identity').checked = false;
            document.getElementById('sa-identity').dispatchEvent(new Event('change', {{ bubbles: true }}));
            document.getElementById('sa-reasoning').checked = true;
            document.getElementById('sa-reasoning').dispatchEvent(new Event('change', {{ bubbles: true }}));
            document.getElementById('sa-maxRequests').value = '1';
            document.getElementById('sa-maxRequests').dispatchEvent(new Event('input', {{ bubbles: true }}));
          }})()
        """)
        page.wait_for("document.getElementById('sa-start').disabled === false")

        # Click start -> confirm dialog -> click approve
        page.eval("document.getElementById('sa-start').click()")
        page.wait_for("document.getElementById('sa-dialog').open === true")
        page.eval("document.querySelector('#sa-dialog-foot [data-act=\"approve\"]').click()")
        assert proto_stub.block_reached.wait(timeout=8.0), 'Slow run never reached stub'
        assert len(proto_stub.inference_calls) == 1

        # Confirm inflight state was persisted to sessionStorage before page reload
        saved_inflight = page.eval("JSON.parse(sessionStorage.getItem('ab_fp_inflight') || 'null')")
        assert saved_inflight and saved_inflight['planId']

        # FULL PAGE RELOAD (tears down WebSocket + destroys entire JS runtime!)
        page.reload()
        page.eval("document.querySelector('[data-page=\"fingerprint\"]').click()")
        page.wait_for("document.getElementById('sa-progress').hidden === false", timeout=10.0)
        prog_ui = page.eval("""
          (() => ({
            progText: document.getElementById('sa-progress').textContent,
            cancelHidden: document.getElementById('sa-cancel').hidden,
            startHidden: document.getElementById('sa-start').hidden,
          }))()
        """)
        assert prog_ui['cancelHidden'] is False and prog_ui['startHidden'] is True
        assert '在途结算' in prog_ui['progText'] and '费用未知' in prog_ui['progText']
        assert '免费' not in prog_ui['progText'] and '0 元' not in prog_ui['progText']
        assert len(proto_stub.inference_calls) == 1, 'Page reload MUST NOT auto-rerun!'

        # Release stub -> browser finishes polling and loads final report with 0 reruns!
        gate.set()
        page.wait_for(
            "document.getElementById('sa-progress').hidden === true && document.getElementById('sa-receipt-banner').hidden === false",
            timeout=15.0,
        )
        assert len(proto_stub.inference_calls) == 1
        rcpt_text = page.eval("document.getElementById('sa-receipt-banner').textContent")
        assert '未重跑' in rcpt_text and '费用未知' in rcpt_text
        assert page.eval("sessionStorage.getItem('ab_fp_inflight')") is None

        # Scenario B: Completed while disconnected -> reload with matching ab_fp_inflight ->
        # automatically loads stored report from lastCompleted, 0 reruns!
        ps_lc, prog_lc = srv.api_post('/api/fingerprint/service/progress', {})
        assert ps_lc == 200 and prog_lc['progress'].get('lastCompleted')
        lc = prog_lc['progress']['lastCompleted']
        page.eval(f"sessionStorage.setItem('ab_fp_inflight', JSON.stringify({json.dumps({'planId': lc['planId'], 'intent': 'new', 'model': MODEL})}))")
        page.reload()
        page.eval("document.querySelector('[data-page=\"fingerprint\"]').click()")
        page.wait_for("document.getElementById('sa-receipt-banner').hidden === false", timeout=10.0)
        assert '未重跑' in page.eval("document.getElementById('sa-receipt-banner').textContent")
        assert len(proto_stub.inference_calls) == 1

        # Scenario C: Backend restarted / lastCompleted lost while disconnected ->
        # shows .sa-recovery-inner warning + recent history, 0 auto-reruns!
        with srv.state._lock:
            srv.state._last_fp_completed = None
        page.eval("sessionStorage.setItem('ab_fp_inflight', JSON.stringify({ planId: 'orphan-plan-999', intent: 'new', model: 'gpt-6.3-astra' }))")
        page.reload()
        page.eval("document.querySelector('[data-page=\"fingerprint\"]').click()")
        page.wait_for("document.getElementById('sa-recovery-banner').hidden === false", timeout=10.0)
        rec_text = page.eval("document.getElementById('sa-recovery-banner').textContent")
        assert '状态待核' in rec_text and '已停止自动重发' in rec_text
        assert len(proto_stub.inference_calls) == 1
    finally:
        gate.set()
        page.close()
        srv.stop()


# ===========================================================================
# 5. Chain 3 (T06 / T07 + Decisions 4A / 5A): Read-only 3-state diff UI,
#    local-compare/enroll (4A), and pre-seeded v1.2.2/v1.2.3 A->B compatibility
# ===========================================================================

def _store_sealed_doc(owner, doc: dict) -> dict:
    raw = doc['evidence']
    r = doc['result']
    ctx = r['context']
    with H.transaction(owner, write=True) as db:
        salt = H._salt(db)
        seal = E.private_id(salt, 'report', raw['id'], doc['sha256'])
        projection = (
            raw['id'],
            H._line(ctx),
            ctx['objectId'],
            raw['prior']['offset'],
            E.canonical(R.index(doc)),
            E.canonical(r['checkpoint']),
            E.canonical(r['routing']['row']),
            E.canonical(H.comparison(doc)),
            seal,
        )
        db.execute('INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?)', (*projection[:-1], E.canonical(doc), seal))
        H._mac(db, salt, 'projection', raw['id'], projection, write=True)
        H._controls(db, salt, raw['id'], write=True)
    return doc


def test_e2e_readonly_diff_4a_local_enroll_and_a_to_b_compat(browser, proto_stub, tmp_path, monkeypatch):
    # Decision 5A hard check
    assert P.scorer_hash() == V123_BASELINE_SCORER_HASH

    proto_stub.reset_counters()
    srv, _, saved = _start_isolated_live_backend(tmp_path, monkeypatch, proto_stub)
    own = srv.state.model_identifier
    page = browser.new_page()
    try:
        # Pre-seed v1.2.2 / v1.2.3 historical reports in service-audit.sqlite3:
        # 1) Same-condition live pair (for comparable diff + A->B supplement merge + export + L1/L2/L3)
        def _live_doc(protocol: str, variant: int, *, max_req: int = 3):
            expected_tasks = {}
            orig_gen = BT.generate
            seq = {'n': 0}

            def cap_gen(seed):
                t = orig_gen(seed)
                expected_tasks.clear()
                expected_tasks.update(t)
                return t

            def invoke(**opts):
                seq['n'] += 1
                pr = str(opts.get('prompt') or '')
                for _, task in expected_tasks.items():
                    if pr == task['prompt']:
                        return dict(
                            text=json.dumps(task['expected']),
                            responseModel=opts['model'],
                            systemFingerprint='dep-v123',
                            replyIdDigest=f'rep-{protocol}-{variant}-{seq["n"]}',
                            wireFormat=f'{protocol}:text',
                            promptTokens=30,
                            completionTokens=15,
                        )
                return dict(
                    text='OK', responseModel=opts['model'], systemFingerprint='dep-v123',
                    replyIdDigest=f'rep-{protocol}-{variant}-{seq["n"]}',
                    wireFormat=f'{protocol}:text', promptTokens=20, completionTokens=5,
                )

            opts = dict(
                model=CLEAN, endpoint=f'{proto_stub.base_url}/{protocol}/v1', provider='v123-prov',
                protocol=protocol, preset='quick', identity=False, routing=False, reasoning=True,
                tools=False, tokenizer=False, knowledge=False, media=False, context=False,
                maxRequests=max_req,
            )
            with monkeypatch.context() as mp:
                mp.setattr(BT, 'generate', cap_gen)
                mp.setattr(PB, '_http_call', invoke)
                return run_svc(own, live=True, options=opts)

        doc_v123_base = _live_doc('openai', 1, max_req=1)  # partial so 'missing' supplement applies
        # A->B supplement merge onto v123 root BEFORE subsequent root runs on the same channel
        proto_stub.reset_counters()
        rec_base = H.recipe(own, doc_v123_base['evidence']['id'])['parameters']
        sup_plan_body = {
            **rec_base,
            'endpoint': f'{proto_stub.base_url}/openai/v1',
            'parentId': doc_v123_base['evidence']['id'],
            'intent': 'missing',
            'maxRequests': 4,
            'concurrency': 1,
        }
        sup_doc = run_svc(own, live=True, options=sup_plan_body)
        merged_v123 = H.merged_report(own, doc_v123_base['evidence']['id'])
        assert merged_v123['supplements']['count'] == 1
        assert FV.verify(dict(merged_v123, batchDocs=[doc_v123_base, sup_doc]))['L2'] is True

        doc_v123_cur = _live_doc('openai', 2, max_req=3)
        # A->B repeat spawns a NEW root report (separate from doc_v123_cur) using original recipe design
        rep_opts = {
            **H.recipe(own, doc_v123_cur['evidence']['id'])['parameters'],
            'endpoint': f'{proto_stub.base_url}/openai/v1',
            'provider': 'v123-prov',
            'parentId': doc_v123_cur['evidence']['id'],
            'intent': 'repeat',
        }
        doc_repeat = run_svc(own, live=True, options=rep_opts)
        assert doc_repeat['evidence']['id'] != doc_v123_cur['evidence']['id']
        assert doc_repeat['evidence']['plan']['intent'] == 'repeat'

        from tests_service_history import synthetic as synth_trusted
        doc_v123_trusted = synth_trusted(own, variant=1)
        H.pin(own, pin(doc_v123_trusted, tier='trusted'))
        doc_cross_proto = _live_doc('responses', 3, max_req=3)

        # Historical-scorer v1.2.2-style doc (scorer mismatch -> read-only L1/L2 passes, diff -> reference_only!)
        raw_hist = deepcopy(doc_v123_cur['evidence'])
        raw_hist['id'] = 'audit-' + '7' * 32
        raw_hist['prior'] = {'seen': [], 'rounds': [], 'timeline': [], 'previous': None, 'baseline': None, 'offset': 0}
        raw_hist['plan']['scorer'] = 'a' * 64
        raw_hist['plan']['binding']['scorer'] = 'a' * 64
        raw_hist['plan']['planId'] = E.digest({k: v for k, v in raw_hist['plan'].items() if k != 'planId'})
        doc_hist_scorer = _store_sealed_doc(own, R.build(raw_hist))

        # Simulation report (triggers insufficient_evidence in diff)
        doc_sim = run_svc(own, model=MODEL, preset='quick', maxRequests=3)

        # Pamela short-answer report with source='http' & canEnroll=True (for Decision 4A real UI enroll + local-compare!)
        # Uses TEST-NET-1 endpoint with monkeypatched PB._http_call (0 external network!)
        pam_seq = {'n': 0}

        def _pamela_reply(**opts):
            pam_seq['n'] += 1
            pr = str(opts.get('prompt') or '')
            if '中文' in pr or '汉字' in pr:
                word = ['水', '火', '风', '山', '林'][pam_seq['n'] % 5]
            elif 'русск' in pr.lower() or 'кирилл' in pr.lower():
                word = ['кот', 'лис', 'волк', 'лев', 'тигр'][pam_seq['n'] % 5]
            elif 'عرب' in pr:
                word = ['قط', 'أسد', 'ذئب', 'نمر', 'صقر'][pam_seq['n'] % 5]
            else:
                word = ['CAT', 'DOG', 'FOX', 'OWL', 'ELK'][pam_seq['n'] % 5]
            return dict(
                text=word,
                responseModel=opts['model'],
                systemFingerprint='dep-pamela-e2e',
                replyIdDigest=f'pam-e2e-{pam_seq["n"]}',
                wireFormat='openai:text',
                promptTokens=18,
                completionTokens=3,
            )

        with monkeypatch.context() as mp:
            mp.setattr(PB, '_http_call', _pamela_reply)
            pam_opts = dict(
                model='anthropic/claude-opus-4', endpoint='https://192.0.2.10/v1', provider='v123-pam',
                protocol='openai', engine='pamela', preset='quick',
                media=False, context=False, concurrency=1,
            )
            doc_pamela_1 = run_svc(own, live=True, options=pam_opts)
            doc_pamela_2 = run_svc(own, live=True, options=pam_opts)
        assert doc_pamela_1['result']['context']['source'] == 'http'
        assert doc_pamela_1['result']['distribution']['canEnroll'] is True
        assert doc_pamela_2['result']['distribution']['canEnroll'] is True
        assert doc_pamela_1['evidence']['id'] != doc_pamela_2['evidence']['id']

        # Verify A->B redacted export matches DB bytes & passes verify_report.py CLI L1/L2 (+ no L4 claims)
        exp_st, exp_body = srv.api_post('/api/fingerprint/service/export', {
            'id': doc_v123_base['evidence']['id'],
            'sha256': merged_v123['sha256'],
        })
        assert exp_st == 200
        exp_file = tmp_path / 'exported-v123-merged.json'
        exp_file.write_text(exp_body['json'], encoding='utf-8')
        cli_l2 = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(ROOT / 'verify_report.py'), str(exp_file), '--level', '2'],
            cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        assert cli_l2.returncode == 0, cli_l2.stderr
        cli_out = json.loads(cli_l2.stdout)
        assert cli_out['L1'] is True and cli_out['L2'] is True and cli_out['L4'] is None
        assert cli_out['batchesVerified'] == 2
        for bad in FORBIDDEN_L4_CLAIMS:
            assert bad not in cli_l2.stdout

        # Historical-scorer read-only L1/L2 fallback passes CLI verify!
        hist_file = tmp_path / 'hist-scorer.json'
        hist_file.write_text(json.dumps(doc_hist_scorer, ensure_ascii=False, indent=2), encoding='utf-8')
        cli_hist = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(ROOT / 'verify_report.py'), str(hist_file), '--level', '2'],
            cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        assert cli_hist.returncode == 0, cli_hist.stderr
        assert json.loads(cli_hist.stdout)['L2'] is True

        # Optional L3 verify with matching numeric local evidence on a numeric v1.2.3 report
        doc_num = run_svc(own, preset='standard')
        num_file = tmp_path / 'v123-num.json'
        num_file.write_text(json.dumps(doc_num, ensure_ascii=False), encoding='utf-8')
        ex_nums = SC.sample_set(own, '', MODEL) + SC.sample_set(own, '', MODEL, True)
        local_ev = tmp_path / 'local-l3.json'
        local_ev.write_text(json.dumps({
            'id': doc_num['evidence']['id'],
            'reference': doc_num['evidence']['plan']['reference'],
            'numeric': [dict(c, attemptId=r['attemptId']) for c, r in zip(ex_nums, doc_num['evidence']['numeric']['rows'], strict=True)],
        }, ensure_ascii=False), encoding='utf-8')
        cli_l3 = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(ROOT / 'verify_report.py'), str(num_file), '--local-evidence', str(local_ev)],
            cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        assert cli_l3.returncode == 0, cli_l3.stderr
        j_l3 = json.loads(cli_l3.stdout)
        assert j_l3['L1'] is True and j_l3['L2'] is True and j_l3['L4'] is None and '数值' in (j_l3['L3'] or '')

        # ---- Now verify REAL FRONTEND rendering of 3-state diff, 4A enroll/compare, and L1-L4 verify UI ----
        page.goto(srv.base_url + '/')
        page.eval("document.querySelector('[data-page=\"fingerprint\"]').click()")
        page.wait_for("document.body.dataset.activePage === 'fingerprint'")

        # Check all 3 diff states via real POST /api/fingerprint/service/diff rendered by BenchServiceViews.diffView
        ui_diffs = page.eval(f"""
          (async () => {{
            const post = async (op, body) => {{
              const r = await fetch('/api/fingerprint/service/' + op, {{
                method: 'POST',
                headers: {{ 'Content-Type': 'application/json', 'X-Bench-Fingerprint': '1' }},
                body: JSON.stringify(body),
              }});
              return await r.json();
            }};
            const V = window.BenchServiceViews;
            const dComp = await post('diff', {{ mode: 'pair', leftId: {json.dumps(doc_v123_base['evidence']['id'])}, rightId: {json.dumps(doc_v123_cur['evidence']['id'])} }});
            const dRef = await post('diff', {{ mode: 'pair', leftId: {json.dumps(doc_v123_cur['evidence']['id'])}, rightId: {json.dumps(doc_cross_proto['evidence']['id'])} }});
            const dHist = await post('diff', {{ mode: 'pair', leftId: {json.dumps(doc_v123_cur['evidence']['id'])}, rightId: {json.dumps(doc_hist_scorer['evidence']['id'])} }});
            const dIns = await post('diff', {{ mode: 'pair', leftId: {json.dumps(doc_v123_cur['evidence']['id'])}, rightId: {json.dumps(doc_sim['evidence']['id'])} }});
            const dTree = await post('diff', {{ mode: 'batch_tree', rootId: {json.dumps(doc_v123_base['evidence']['id'])} }});
            const dRep = await post('diff', {{ mode: 'batch_tree', rootId: {json.dumps(doc_repeat['evidence']['id'])} }});

            const renderInto = (d) => {{
              const box = document.createElement('div');
              box.innerHTML = V.diffView(d, {{ offline: false, busy: false }});
              const el = box.querySelector('.sa-diff-view');
              return {{
                level: el?.dataset?.comparability,
                allowDelta: el?.dataset?.allowDelta,
                thCount: box.querySelectorAll('.sa-compare-table thead th').length,
                deltaCells: box.querySelectorAll('.sa-diff-delta').length,
                text: box.textContent,
              }};
            }};
            return {{
              comp: renderInto(dComp),
              ref: renderInto(dRef),
              hist: renderInto(dHist),
              ins: renderInto(dIns),
              treeActions: dTree.recommendedActions.map(a => [a.intent, a.treeBehavior]),
              repeatIsNewRoot: dRep.batchLineage.isRepeatRoot,
            }};
          }})()
        """)
        assert ui_diffs['comp']['level'] == 'comparable' and ui_diffs['comp']['allowDelta'] == 'true'
        assert ui_diffs['comp']['thCount'] == 4
        assert ui_diffs['ref']['level'] == 'reference_only' and ui_diffs['ref']['allowDelta'] == 'false'
        assert ui_diffs['ref']['thCount'] == 3 and ui_diffs['ref']['deltaCells'] == 0
        assert '协议' in ui_diffs['ref']['text']
        assert ui_diffs['hist']['level'] == 'reference_only' and ui_diffs['hist']['allowDelta'] == 'false'
        assert '评分器' in ui_diffs['hist']['text']
        assert ui_diffs['ins']['level'] == 'insufficient_evidence' and ui_diffs['ins']['allowDelta'] == 'false'
        assert ui_diffs['ins']['thCount'] == 3 and ui_diffs['ins']['deltaCells'] == 0
        assert '演示' in ui_diffs['ins']['text']
        action_map = dict(ui_diffs['treeActions'])
        for inc in ('missing', 'anomalies', 'version', 'routing'):
            assert action_map[inc] == 'attach_to_root'
        assert action_map['repeat'] == 'new_root'
        assert ui_diffs['repeatIsNewRoot'] is True

        # Decision 4A: Open real Pamela report #1 in UI -> click word-enroll (calls enroll + sha256 + confirm:true)
        # Backend enroll_local intentionally ignores caller label and stores local/<sourceRunId> (grade L, removable).
        # Then open Pamela report #2 (same channel/objectId/wireTag) -> click word-compare (calls local-compare + sha256)
        # -> compares #2 against enrolled local/<pam1_id> and renders JSD!
        pam1_id = doc_pamela_1['evidence']['id']
        pam2_id = doc_pamela_2['evidence']['id']
        expected_local_id = f'local/{pam1_id}'
        page.eval("document.querySelector('#sa-view-tabs [data-view=\"history\"]').click()")
        page.wait_for(f"document.querySelector('[data-act=\"read\"][data-id=\"{pam1_id}\"]') !== null")
        page.eval(f"document.querySelector('[data-act=\"read\"][data-id=\"{pam1_id}\"]').click()")
        page.wait_for("document.getElementById('sa-dialog').open === true")
        page.eval("""
          (() => {
            window.prompt = () => 'anthropic/claude-opus-4';
            document.querySelectorAll('#sa-dialog .sa-evidence details').forEach(d => { d.open = true; });
          })()
        """)
        page.wait_for("document.querySelector('#sa-dialog [data-act=\"word-enroll\"]') !== null")
        page.eval("document.querySelector('#sa-dialog [data-act=\"word-enroll\"]').click()")
        # Wait until local bank receives enrolled record local/<pam1_id> (grade L)
        deadline = time.monotonic() + 8.0
        enrolled_rec = None
        while time.monotonic() < deadline:
            _, reg = srv.api_post('/api/fingerprint/service/registry', {})
            for r in reg.get('records', []):
                if r.get('removable') and r.get('model') == expected_local_id:
                    enrolled_rec = r
                    break
            if enrolled_rec is not None:
                break
            time.sleep(0.1)
        assert enrolled_rec is not None, 'word-enroll did not persist local/<runId> to registry via enroll + sha256 + confirm:true'
        assert enrolled_rec['grade'] == 'L' and enrolled_rec['source'] == '本机'
        page.eval("document.getElementById('sa-close').click()")

        # Open Pamela report #2 and click word-compare -> opens local comparison dialog via real local-compare + sha256
        page.wait_for(f"document.querySelector('[data-act=\"read\"][data-id=\"{pam2_id}\"]') !== null")
        page.eval(f"document.querySelector('[data-act=\"read\"][data-id=\"{pam2_id}\"]').click()")
        page.wait_for("document.getElementById('sa-dialog').open === true")
        page.eval("document.querySelectorAll('#sa-dialog .sa-evidence details').forEach(d => { d.open = true; })")
        page.wait_for("document.querySelector('#sa-dialog [data-act=\"word-compare\"]') !== null")
        page.eval("document.querySelector('#sa-dialog [data-act=\"word-compare\"]').click()")
        page.wait_for("document.getElementById('sa-dialog').dataset.panel === 'word-compare'")
        cmp_text = page.eval("document.getElementById('sa-dialog-body').textContent")
        assert expected_local_id in cmp_text and 'JSD' in cmp_text
        page.eval("document.getElementById('sa-close').click()")

        # Local verify dialog UI wording boundary (L1/L2/L3/L4, zero L4 / official certification claims!)
        page.eval(f"document.querySelector('[data-act=\"read\"][data-id=\"{doc_v123_base['evidence']['id']}\"]').click()")
        page.wait_for("document.getElementById('sa-dialog').open === true")
        page.eval("document.querySelectorAll('#sa-dialog .sa-evidence details').forEach(d => { d.open = true; })")
        page.eval("document.querySelector('#sa-dialog [data-act=\"verify\"]').click()")
        page.wait_for("document.getElementById('sa-dialog').dataset.panel === 'verify'")
        verify_ui_text = page.eval("document.getElementById('sa-dialog-body').textContent + ' ' + document.getElementById('sa-dialog-foot').textContent")
        assert 'L1' in verify_ui_text and 'L2' in verify_ui_text and 'L3' in verify_ui_text and 'L4' in verify_ui_text
        assert '本机自测不可用' in verify_ui_text
        for bad in FORBIDDEN_L4_CLAIMS:
            assert bad not in verify_ui_text
        page.eval("document.querySelector('#sa-dialog-foot [data-act=\"close\"]').click()")
    finally:
        page.close()
        srv.stop()


# ===========================================================================
# 6. Chain 4 (T09): Dual UI narrow viewports (1280x720, 900x700 @ 100/125/150%),
#    auto-expand narrow disambig, pinned dialog footer, Tab/Enter/Esc & reduced-motion
# ===========================================================================

def test_e2e_dual_ui_narrow_viewports_dpi_keyboard_and_reduced_motion(browser, proto_stub, tmp_path, monkeypatch):
    proto_stub.reset_counters()
    srv, _, saved = _start_isolated_live_backend(tmp_path, monkeypatch, proto_stub)
    page = browser.new_page()
    try:
        page.goto(srv.base_url + '/')

        # Jump from Monitor to Fingerprint so event banner + disambig are populated
        page.eval("""
          (() => {
            const btn = [...document.querySelectorAll('#monitor-source-rail button')]
              .find(b => b.dataset.source === 'claude' || b.textContent.toLowerCase().includes('claude'));
            if (btn) btn.click();
          })()
        """)
        page.wait_for("document.getElementById('btn-health-goto-fp') !== null")
        page.eval("document.getElementById('btn-health-goto-fp').click()")
        page.wait_for("document.body.dataset.activePage === 'fingerprint' && document.getElementById('sa-event-banner').hidden === false")

        # Keyboard ArrowDown + Enter on passive matrix table
        page.eval("""
          (() => {
            const row = document.querySelector('#fp-l0-tbody tr[data-fp-row]');
            if (row) row.focus();
          })()
        """)
        page.press_key('ArrowDown')
        page.press_key('Enter')
        assert page.eval("Boolean(document.querySelector('#fp-l0-tbody tr[data-selected=\"true\"]'))") is True

        # Confirm target -> opens detect view with disambig bar
        page.eval("document.querySelector('[data-act=\"event-confirm-detect\"]').click()")
        page.wait_for("document.getElementById('sa-detect').hidden === false && document.getElementById('sa-disambig-bar').hidden === false")

        # Test all 4 required viewport / DPI scaling combinations
        viewports = [
            ('1280x720@100%', 1280, 720, 1.0),
            ('900x700@100%', 900, 700, 1.0),
            ('900x700@125%', 720, 560, 1.25),
            ('900x700@150%', 600, 467, 1.5),
        ]
        for label, vw, vh, scale in viewports:
            page.set_viewport(vw, vh, scale)
            time.sleep(0.05)
            geom = page.eval("""
              (() => {
                const rect = (el) => {
                  if (!el) return null;
                  const r = el.getBoundingClientRect();
                  return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, w: r.width, h: r.height };
                };
                return {
                  iw: window.innerWidth,
                  ih: window.innerHeight,
                  narrowCollapsed: document.getElementById('sa-target-strip')?.dataset?.narrowCollapsed,
                  banner: rect(document.getElementById('sa-event-banner')),
                  returnBtn: rect(document.querySelector('[data-act="return-monitor"]')),
                  disambig: rect(document.getElementById('sa-disambig-bar')),
                  firstOpt: rect(document.querySelector('.sa-disambig-opt')),
                };
              })()
            """)
            assert geom['narrowCollapsed'] == 'false', f'{label}: narrow target strip must auto-expand during disambig'
            assert geom['banner']['w'] > 0 and geom['banner']['h'] > 0, (label, geom)
            assert geom['returnBtn']['w'] > 0 and geom['returnBtn']['right'] <= geom['iw'] + 2, (label, geom)
            assert geom['disambig']['w'] > 0 and geom['disambig']['h'] > 0, (label, geom)
            assert geom['firstOpt']['w'] > 0 and geom['firstOpt']['right'] <= geom['iw'] + 2, (label, geom)

        # Pick Relay Alpha so confirm dialog can open
        page.eval(f"""document.querySelector('[data-disambig-provider="{saved['alpha']['id']}"]').click()""")
        page.wait_for("document.getElementById('sa-start').disabled === false")

        # Verify confirm dialog footer buttons stay pinned & unclipped across all 4 viewports (incl. 600x467 @ 150%!)
        for label, vw, vh, scale in viewports:
            page.set_viewport(vw, vh, scale)
            page.eval("document.getElementById('sa-start').focus(); document.getElementById('sa-start').click();")
            page.wait_for("document.getElementById('sa-dialog').open === true")
            time.sleep(0.05)
            dlg = page.eval("""
              (() => {
                const r = (el) => el ? el.getBoundingClientRect() : null;
                const d = r(document.getElementById('sa-dialog'));
                const f = r(document.getElementById('sa-dialog-foot'));
                const ok = r(document.querySelector('#sa-dialog-foot [data-act="approve"]'));
                const back = r(document.querySelector('#sa-dialog-foot [data-act="close"]'));
                return {
                  iw: window.innerWidth,
                  ih: window.innerHeight,
                  activeAct: document.activeElement?.dataset?.act || document.activeElement?.id || '',
                  dialogBottom: d?.bottom,
                  footBottom: f?.bottom,
                  okRect: ok ? { left: ok.left, right: ok.right, top: ok.top, bottom: ok.bottom, w: ok.width, h: ok.height } : null,
                  backRect: back ? { left: back.left, right: back.right, top: back.top, bottom: back.bottom, w: back.width, h: back.height } : null,
                };
              })()
            """)
            # Safe focus: default focus MUST NOT land on「确认并开始」
            assert dlg['activeAct'] != 'approve', f'{label}: accidental Enter risk on approve!'
            assert dlg['okRect'] and dlg['okRect']['w'] > 0 and dlg['okRect']['h'] > 0, (label, dlg)
            assert dlg['backRect'] and dlg['backRect']['w'] > 0 and dlg['backRect']['h'] > 0, (label, dlg)
            assert dlg['okRect']['bottom'] <= dlg['ih'] + 2, f'{label}: approve button clipped below viewport: {dlg}'
            assert dlg['backRect']['bottom'] <= dlg['ih'] + 2, f'{label}: close button clipped below viewport: {dlg}'
            assert dlg['okRect']['right'] <= dlg['iw'] + 2, f'{label}: approve button clipped right: {dlg}'

            # Esc closes dialog AND restores focus to #sa-start
            page.press_key('Escape')
            page.wait_for("document.getElementById('sa-dialog').open === false")
            assert page.eval("document.activeElement?.id") == 'sa-start', f'{label}: focus not restored after Esc'

        # Keyboard Esc layered focus return: model drawer -> #fp-id-model; advanced drawer -> #sa-adv-trigger
        page.set_viewport(1280, 720, 1.0)
        page.eval("document.getElementById('fp-id-model').focus(); document.getElementById('fp-id-model').click();")
        page.wait_for("document.getElementById('fp-spec-model-drawer').dataset.open === 'true'")
        page.press_key('Escape')
        page.wait_for("document.getElementById('fp-spec-model-drawer').dataset.open !== 'true'")
        assert page.eval("document.activeElement?.id") == 'fp-id-model'

        page.eval("document.getElementById('sa-adv-trigger').focus(); document.getElementById('sa-adv-trigger').click();")
        page.wait_for("document.getElementById('sa-adv-drawer').dataset.state === 'open'")
        page.press_key('Escape')
        page.wait_for("document.getElementById('sa-adv-drawer').dataset.state === 'closed'")
        assert page.eval("document.activeElement?.id") == 'sa-adv-trigger'

        # prefers-reduced-motion: reduce -> matches media query & disables dialog animation
        page.set_reduced_motion(True)
        page.eval("document.getElementById('sa-start').click()")
        page.wait_for("document.getElementById('sa-dialog').open === true")
        rm = page.eval("""
          (() => ({
            matches: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
            dialogAnim: getComputedStyle(document.getElementById('sa-dialog')).animationName,
          }))()
        """)
        assert rm['matches'] is True
        assert rm['dialogAnim'] == 'none'
        page.press_key('Escape')
        assert len(proto_stub.inference_calls) == 0
    finally:
        page.close()
        srv.stop()
