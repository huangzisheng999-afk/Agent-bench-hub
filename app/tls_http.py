"""Unified strict TLS/HTTPS helper for Agent Bench.

Uses the OS native trust store via ``truststore`` (Windows CryptoAPI / macOS
Security / Linux OpenSSL) so fresh Windows 11 installations automatically
validate public and enterprise CAs without disabling certificate verification.
If the OS trust store fails solely because a public root CA is not yet cached
locally (e.g. offline/blocked Windows Update CTL on a clean VM), retries once
with a strict ``certifi`` CA bundle (still ``CERT_REQUIRED`` +
``check_hostname=True``). Never disables TLS verification or accepts untrusted
or self-signed certificates.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import http.client
import socket
import ssl
import io
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

_ORIG_URLOPEN = urllib.request.urlopen

_NON_FALLBACK_TLS_MARKERS = (
    'certificate has expired',
    'hostname mismatch',
    "doesn't match",
    'ip address mismatch',
    'revoked',
    'self-signed',
    'self signed',
    'depth_zero_self_signed',
    'self_signed_cert_in_chain',
    'cert_has_expired',
    'cert_revoked',
    'not yet valid',
)

_MISSING_ISSUER_MARKERS = (
    'unable to get local issuer certificate',
    'unable to verify the first certificate',
    'unable to get issuer certificate',
    'untrusted root',
    'cert_e_untrustedroot',
    'cert_e_chaining',
    'certificate verify failed',
)


class ProbeCancelled(RuntimeError):
    pass


_ACTIVE = ContextVar('bench_http_boundary', default=None)


class _Boundary:
    """One attempt, one owner. No process-wide socket hooks or detached requests."""

    def __init__(self, deadline, cancel):
        self.deadline, self.cancel = deadline, cancel
        self.status = None
        self.wire = 'not_started'

    def remaining(self):
        if self.cancel and self.cancel.is_set():
            raise ProbeCancelled('已取消')
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError('请求已截止')
        return left

    def connect(self, address, timeout, source_address):
        # Check again after synchronous system DNS and before each address.
        # TCP and the native TLS handshake each get only the remaining time.
        self.wire = 'connecting'
        self.remaining()
        records = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
        error = OSError('无可用地址')
        for family, kind, proto, _, addr in records:
            left = self.remaining()
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(min(timeout, left))
                if source_address:
                    sock.bind(source_address)
                sock.connect(addr)
                sock.settimeout(min(timeout, self.remaining()))
                return sock
            except OSError as exc:
                error = exc
                sock.close()
            except BaseException:
                sock.close()
                raise
        raise error

class _TimedReader(io.RawIOBase):
    """Bound every recv, including HTTP headers, chunk framing and error bodies.

    Retain the original file for socket lifetime only. A timeout poisons the
    standard makefile reader, so perform the interruptible reads on the socket.
    """

    def __init__(self, sock, owner, guard):
        self.sock, self.owner, self.guard = sock, owner, guard

    def readable(self):
        return True

    def readinto(self, buffer):
        prev = self.sock.gettimeout()
        try:
            while True:
                left = self.guard.remaining()
                self.sock.settimeout(min(.05, left) if self.guard.cancel else left)
                try:
                    return self.sock.recv_into(buffer)
                except TimeoutError:
                    self.guard.remaining()
        finally:
            try:
                self.sock.settimeout(prev)
            except OSError:
                pass

    def close(self):
        try:
            self.owner.close()
        finally:
            super().close()


@contextmanager
def attempt_boundary(deadline, cancel=None):
    guard = _Boundary(deadline, cancel)
    token = _ACTIVE.set(guard)
    try:
        try:
            yield guard
        except Exception as exc:
            # Preserve rate/permission decisions even when the error body stalls.
            if not getattr(exc, 'status_code', None):
                guard.remaining()
            raise
        if guard.wire != 'not_started':
            guard.remaining()
    finally:
        _ACTIVE.reset(token)


def _handlers(guard, context):
    class Response(http.client.HTTPResponse):
        def __init__(self, sock, *args, **kwargs):
            super().__init__(sock, *args, **kwargs)
            self.fp = io.BufferedReader(_TimedReader(sock, self.fp, guard))

    class Bound:
        response_class = Response

        def connect(self):
            self._create_connection = guard.connect
            super().connect()
            guard.remaining()

        def _tunnel(self):
            self._tunneling = True
            try:
                super()._tunnel()
            finally:
                self._tunneling = False
            if self.sock is not None:
                left = guard.remaining()
                timeout = self.timeout
                if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    left = min(timeout, left)
                self.sock.settimeout(left)

        def send(self, data):
            if self.sock is None:
                self.connect()
            self.sock.settimeout(guard.remaining())
            if not getattr(self, '_tunneling', False):
                guard.wire = 'writing'
            return super().send(data)

        def request(self, *args, **kwargs):
            guard.remaining()
            super().request(*args, **kwargs)
            guard.wire = 'sent'

        def getresponse(self):
            response = super().getresponse()
            guard.status = response.status
            return response

    class HTTP(Bound, http.client.HTTPConnection):
        pass

    class HTTPS(Bound, http.client.HTTPSConnection):
        pass

    class Plain(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(HTTP, req)

    class Secure(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(HTTPS, req, context=self._context)

    return Plain(), Secure(context=context)


class TlsCertificateError(RuntimeError):
    """Raised when strict HTTPS TLS certificate verification fails."""


def _iter_exc_chain(exc: BaseException):
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        nxt = getattr(cur, 'reason', None)
        if isinstance(nxt, BaseException) and id(nxt) not in seen:
            cur = nxt
            continue
        nxt = cur.__cause__ or cur.__context__
        cur = nxt if isinstance(nxt, BaseException) else None


def is_tls_cert_error(exc: BaseException) -> bool:
    """Return True when ``exc`` (or its wrapped reason/cause) is a TLS cert error."""
    for item in _iter_exc_chain(exc):
        if isinstance(item, (TlsCertificateError, ssl.SSLCertVerificationError)):
            return True
        if isinstance(item, ssl.SSLError):
            msg = str(item).lower()
            if 'certificate_verify_failed' in msg or 'certificate verify failed' in msg or 'cert' in msg:
                return True
        msg = str(item).lower()
        if 'certificate_verify_failed' in msg or 'certificate verify failed' in msg:
            return True
    return False


def _is_missing_root_error(exc: BaseException) -> bool:
    """True only when TLS failed due to a missing public issuer/root CA."""
    if not is_tls_cert_error(exc):
        return False
    combined = ' '.join(str(item).lower() for item in _iter_exc_chain(exc))
    if any(marker in combined for marker in _NON_FALLBACK_TLS_MARKERS):
        return False
    return any(marker in combined for marker in _MISSING_ISSUER_MARKERS)


def format_tls_error(exc: BaseException) -> str:
    """Return a concise, user-facing TLS certificate diagnostic message."""
    for item in _iter_exc_chain(exc):
        if isinstance(item, ssl.SSLCertVerificationError):
            detail = getattr(item, 'verify_message', '') or str(item)
            return f'TLS 证书校验失败：{detail}'
    for item in _iter_exc_chain(exc):
        if isinstance(item, ssl.SSLError):
            return f'TLS 证书校验失败：{item}'
    return f'TLS 证书校验失败：{exc}'


def _build_truststore_context() -> ssl.SSLContext | None:
    try:
        import truststore  # type: ignore[import-untyped]
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx
    except Exception:
        return None


def _build_certifi_context() -> ssl.SSLContext | None:
    try:
        import certifi  # type: ignore[import-untyped]
        cafile = certifi.where()
        if not cafile:
            return None
        ctx = ssl.create_default_context(cafile=cafile)
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx
    except Exception:
        return None


_SSL_CTX_LOCK = threading.Lock()
_SSL_CTX_CACHE: tuple[tuple[Any, Any], tuple[ssl.SSLContext, str]] | None = None


def build_ssl_context() -> tuple[ssl.SSLContext, str]:
    """Build the primary strict SSLContext and return ``(context, backend_name)``."""
    global _SSL_CTX_CACHE
    builders = (_build_truststore_context, _build_certifi_context)
    with _SSL_CTX_LOCK:
        if _SSL_CTX_CACHE is not None and _SSL_CTX_CACHE[0] == builders:
            return _SSL_CTX_CACHE[1]
    ctx = _build_truststore_context()
    if ctx is not None:
        result = (ctx, 'truststore')
    else:
        ctx = _build_certifi_context()
        if ctx is not None:
            result = (ctx, 'certifi')
        else:
            ctx = ssl.create_default_context()
            ctx.check_hostname = True
            ctx.verify_mode = ssl.CERT_REQUIRED
            result = (ctx, 'stdlib')
    with _SSL_CTX_LOCK:
        _SSL_CTX_CACHE = (builders, result)
    return result


def _request_url(req: Any) -> str:
    if isinstance(req, str):
        return req
    return str(getattr(req, 'full_url', '') or '')


def _call_urlopen(
    urlopen_fn: Callable[..., Any],
    req: Any,
    *,
    timeout: float,
    context: ssl.SSLContext | None,
) -> Any:
    if context is None:
        return urlopen_fn(req, timeout=timeout)
    try:
        return urlopen_fn(req, timeout=timeout, context=context)
    except TypeError:
        # Preserve compatibility with unit-test monkeypatches whose signature is
        # ``fake_urlopen(req, timeout=...)`` without a ``context`` keyword.
        if urlopen_fn is _ORIG_URLOPEN:
            raise
        return urlopen_fn(req, timeout=timeout)


def urlopen_secure(
    req: Any,
    *,
    timeout: float = 25.0,
    urlopen_fn: Callable[..., Any] | None = None,
    single_attempt: bool = False,
) -> Any:
    """Open an HTTP/HTTPS request with strict TLS verification and clear TLS errors."""
    fn = urllib.request.urlopen if urlopen_fn is None else urlopen_fn
    url = _request_url(req)
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if single_attempt and fn is _ORIG_URLOPEN:
        # Never resubmit or follow a redirect outside a metered operation.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        def fn(request, *, timeout, context=None):
            guard = _ACTIVE.get()
            handlers = _handlers(guard, context) if guard else (urllib.request.HTTPSHandler(context=context),)
            opener = urllib.request.build_opener(NoRedirect(), *handlers)
            if guard:
                timeout = min(timeout, guard.remaining())
            return opener.open(request,timeout=timeout)
    if scheme != 'https':
        return _call_urlopen(fn, req, timeout=timeout, context=None)

    primary_ctx, backend = build_ssl_context()
    try:
        return _call_urlopen(fn, req, timeout=timeout, context=primary_ctx)
    except Exception as exc:
        if not is_tls_cert_error(exc):
            raise
        if not single_attempt and backend != 'certifi' and _is_missing_root_error(exc):
            certifi_ctx = _build_certifi_context()
            if certifi_ctx is not None:
                try:
                    return _call_urlopen(fn, req, timeout=timeout, context=certifi_ctx)
                except Exception as fallback_exc:
                    if is_tls_cert_error(fallback_exc):
                        raise TlsCertificateError(format_tls_error(fallback_exc)) from None
                    raise
        raise TlsCertificateError(format_tls_error(exc)) from None
