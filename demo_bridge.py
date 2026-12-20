"""Local, opt-in transport from Penpot's read-only plugin to the running Demo."""
from concurrent.futures import Future, TimeoutError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
from pathlib import Path
from queue import SimpleQueue
import secrets
from threading import Thread

from ui_demo_style import decode_layers

PENPOT = ('http://localhost:9001', 'http://127.0.0.1:9001')
HOST = '127.0.0.1'
PORT = 9148
ORIGIN = f'http://{HOST}:{PORT}'
FILES = {'/manifest.json': 'application/json', '/plugin.js': 'text/javascript',
         '/panel.js': 'text/javascript', '/ui.html': 'text/html', '/icon.svg': 'image/svg+xml'}


def serve(port=PORT):
    secret = secrets.token_urlsafe(32)
    jobs = SimpleQueue()
    root = Path(__file__).with_name('plugin')

    class API(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def allowed_host(self):
            return self.headers.get('Host') == service_origin.removeprefix('http://')

        def respond(self, status, body=b'', content_type='application/json', cors=None):
            self.send_response(status)
            self.send_header('Content-Type', content_type + '; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(body)))
            if cors:
                self.send_header('Access-Control-Allow-Origin', cors)
                self.send_header('Vary', 'Origin')
                self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Bench-Demo-Token')
                self.send_header('Access-Control-Allow-Methods', 'POST, OPTIONS')
            if self.path == '/ui.html':
                self.send_header('Content-Security-Policy',
                    f"default-src 'none'; script-src {service_origin}; style-src 'unsafe-inline'; "
                    f"connect-src {service_origin}; frame-ancestors {' '.join(PENPOT)}")
            self.end_headers()
            self.wfile.write(body)

        def report(self, status, detail, cors=None):
            self.respond(status, json.dumps(dict(message=detail), ensure_ascii=False).encode(),
                         cors=cors)

        def do_GET(self):
            if not self.allowed_host() or self.path not in FILES:
                self.report(404, 'Not found.')
                return
            data = (root/self.path[1:]).read_bytes().replace(ORIGIN.encode(), service_origin.encode())
            if self.path == '/ui.html':
                data = data.replace(b'__BENCH_DEMO_TOKEN__', secret.encode())
            origin = self.headers.get('Origin')
            self.respond(200, data, FILES[self.path],
                         cors=origin if self.path != '/ui.html' and origin in PENPOT else None)

        def valid_source(self):
            return (self.allowed_host() and self.path == '/apply' and
                    self.headers.get('Origin') in (service_origin, 'null'))

        def do_OPTIONS(self):
            if not self.valid_source():
                self.report(403, 'Forbidden.')
            else:
                self.respond(204, cors=self.headers['Origin'])

        def do_POST(self):
            # Windows may reset the connection before a 403 reaches the client
            # if a pending POST body is left unread. Bound both size and wait;
            # never decode or enqueue anything before checking the request.
            try:
                n = int(self.headers.get('Content-Length', 0))
            except ValueError:
                n = 0
            body = b''
            if 0 < n <= 60_000:
                self.connection.settimeout(2)
                try:
                    body = self.rfile.read(n)
                except TimeoutError:
                    self.report(408, '接收插件数据超时。')
                    return
            if not self.valid_source():
                self.report(403, 'Forbidden.')
                return
            origin = self.headers['Origin']
            if not hmac.compare_digest(self.headers.get('X-Bench-Demo-Token',''), secret):
                self.report(403, '请关闭并重新打开插件，配对码已更新。', origin)
                return
            try:
                if not body or len(body) != n:
                    raise ValueError('插件数据大小无效。')
                layers = json.loads(body)
                if not isinstance(layers, list):
                    raise ValueError('插件没有发送图层。')
                style = decode_layers(layers)
            except (ValueError, TypeError, UnicodeError) as exc:
                self.report(400, str(exc), origin)
                return
            done = Future()
            jobs.put((style, done))
            try:
                self.report(200, done.result(timeout=3), origin)
            except TimeoutError:
                done.cancel()
                self.report(503, 'Demo 尚未刷新；切回 Demo 后重试。', origin)
            except Exception as exc:
                self.report(422, str(exc), origin)

    server = ThreadingHTTPServer((HOST, port), API)
    service_origin = f'http://{HOST}:{server.server_port}'
    Thread(target=server.serve_forever, daemon=True).start()
    return server, jobs
