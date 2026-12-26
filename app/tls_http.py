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

import ssl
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


def build_ssl_context() -> tuple[ssl.SSLContext, str]:
    """Build the primary strict SSLContext and return ``(context, backend_name)``."""
    ctx = _build_truststore_context()
    if ctx is not None:
        return ctx, 'truststore'
    ctx = _build_certifi_context()
    if ctx is not None:
        return ctx, 'certifi'
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx, 'stdlib'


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
) -> Any:
    """Open an HTTP/HTTPS request with strict TLS verification and clear TLS errors."""
    fn = urllib.request.urlopen if urlopen_fn is None else urlopen_fn
    url = _request_url(req)
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if scheme != 'https':
        return _call_urlopen(fn, req, timeout=timeout, context=None)

    primary_ctx, backend = build_ssl_context()
    try:
        return _call_urlopen(fn, req, timeout=timeout, context=primary_ctx)
    except Exception as exc:
        if not is_tls_cert_error(exc):
            raise
        if backend != 'certifi' and _is_missing_root_error(exc):
            certifi_ctx = _build_certifi_context()
            if certifi_ctx is not None:
                try:
                    return _call_urlopen(fn, req, timeout=timeout, context=certifi_ctx)
                except Exception as fallback_exc:
                    if is_tls_cert_error(fallback_exc):
                        raise TlsCertificateError(format_tls_error(fallback_exc)) from None
                    raise
        raise TlsCertificateError(format_tls_error(exc)) from None
