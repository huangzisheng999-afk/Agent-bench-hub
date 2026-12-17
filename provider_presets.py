"""Named HTTP presets. Only the live process reads the current user's Windows vault."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

PROVIDERS = {
    'go': ('opencode go', 'https://opencode.ai/zen/go/v1'),
    'd1': ('D1 api', 'https://d1api.xin/v1'),
}
GO_MESSAGES = 'https://opencode.ai/inference/go/anthropic/v1'


DEFAULTS = {name: base for name, (_, base) in PROVIDERS.items()}
DEFAULTS.update({"go-messages": GO_MESSAGES, "custom": ""})
VAULT_PREFIX = "AgentBench/OpenSource/v1/"
CUSTOM_TARGET = VAULT_PREFIX + "custom"


def profile(payload):
    name = payload.get("provider", "custom")
    protocol = payload.get("protocol", "openai")
    if not isinstance(name, str) or name not in ("go", "d1", "custom"):
        raise ValueError("未知 API 配置")
    if payload.get("mode", "http") != "http" or protocol not in ("openai", "responses", "anthropic"):
        raise ValueError("请选择支持的 HTTP 协议")
    # The Messages API has a different default URL. Never share a credential implicitly.
    return "go-messages" if name == "go" and protocol == "anthropic" else name


def custom_fields(payload):
    url = payload.get('endpoint', '')
    key = payload.get('apiKey', '')
    if not isinstance(url,str) or not isinstance(key,str):
        raise ValueError('请检查自定义接口地址和密钥')
    url = url.strip().rstrip('/')
    key = key.strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError('接口地址格式不正确') from None
    if (parts.scheme not in ('https','http') or not parts.hostname or parts.username is not None
            or port == 0 or any(c in url for c in ('?', '#', '\\'))
            or not url.isprintable() or any(c.isspace() for c in url)):
        raise ValueError('请填写 HTTP 或 HTTPS 接口地址，不含账号、查询参数或片段')
    if key and (not key.isascii() or not key.isprintable()):
        raise ValueError('API Key 格式不正确')
    if key and parts.scheme == 'http' and parts.hostname not in ('localhost','127.0.0.1','::1'):
        raise ValueError('携带密钥时请使用 HTTPS 或本机回环地址')
    return url, key


def custom_vault(*, slot="custom", save=None, delete=False):
    """Keep each URL/key pair in a single per-user Windows credential."""
    if slot not in DEFAULTS:
        raise ValueError("未知配置")
    try:
        import pywintypes
        import win32cred as vault
    except ImportError:
        raise RuntimeError("本机保存需要 Windows 和 pywin32，可以临时输入密钥") from None
    target = VAULT_PREFIX + slot
    try:
        if delete:
            vault.CredDelete(target, vault.CRED_TYPE_GENERIC, 0)
            return "", ""
        if save is not None:
            data = json.dumps(save, ensure_ascii=False)
            if len(data.encode("utf-16-le")) > 2560:
                raise RuntimeError("配置过长，无法保存到 Windows 凭据管理器")
            vault.CredWrite(dict(Type=vault.CRED_TYPE_GENERIC, TargetName=target,
                                 UserName="Agent Bench", CredentialBlob=data,
                                 Persist=vault.CRED_PERSIST_LOCAL_MACHINE), 0)
            return save
        raw = vault.CredRead(target, vault.CRED_TYPE_GENERIC)["CredentialBlob"]
        record = json.loads(raw.decode("utf-16-le") if isinstance(raw, bytes) else raw)
        if isinstance(record, dict):
            return custom_fields(record)
    except pywintypes.error as exc:
        if save is None and exc.winerror == 1168:
            return "", ""
    except (UnicodeError, ValueError, KeyError, TypeError):
        pass
    raise RuntimeError("无法访问配置，请检查 Windows 凭据管理器")


def custom_settings(payload, *, live):
    slot = profile(payload)
    action = payload.get("action")
    url = key = ""
    if action == "save":
        url, key = custom_fields(payload)
        if live:
            custom_vault(slot=slot, save=dict(endpoint=url, apiKey=key))
    elif action in ("load", "reset"):
        if live:
            url, key = custom_vault(slot=slot, delete=action == "reset")
    else:
        raise ValueError("未知配置操作")
    return dict(endpoint=url or DEFAULTS[slot], hasKey=bool(key), saved=bool(live and url))


def resolve(payload, *, live):
    if "provider" not in payload:
        return payload
    slot = profile(payload)
    default = DEFAULTS[slot]
    url, key = custom_fields({"endpoint": payload.get("endpoint", default),
                              "apiKey": payload.get("apiKey", "")})
    if not live:
        return dict(payload, endpoint=default or "https://custom-demo.invalid/v1", apiKey="")
    if payload.get("useSavedKey") is True:
        if key or "endpoint" not in payload:
            raise ValueError("请确认已保存密钥对应的地址")
        saved_url, saved_key = custom_vault(slot=slot)
        if saved_url != url or not saved_key:
            raise ValueError("已保存凭据与当前配置不匹配，请重新填写")
        key = saved_key
    return dict(payload, endpoint=url, apiKey=key)
