"""User-defined custom HTTP provider configs. Secrets stay in Windows Credential Manager."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

DEMO_DIR = Path(__file__).resolve().parent
DEFAULT_STORE_PATH = DEMO_DIR / 'custom_providers.json'
STORE_PATH = DEFAULT_STORE_PATH
CRED_PREFIX = 'AgentBench/CustomProvider/v1/'


def _store_path(*, writing: bool = False) -> Path:
    if STORE_PATH != DEFAULT_STORE_PATH:
        return Path(STORE_PATH)
    env_file = os.environ.get('AGENT_BENCH_PROVIDERS_FILE', '').strip()
    if env_file:
        return Path(env_file).expanduser().resolve()
    env_home = os.environ.get('AGENT_BENCH_HOME', '').strip()
    if env_home:
        return Path(env_home).expanduser().resolve() / 'custom_providers.json'
    if writing and os.environ.get('PYTEST_CURRENT_TEST'):
        raise RuntimeError(
            'Refusing to write to the source-tree custom_providers.json during pytest; '
            'set AGENT_BENCH_HOME or monkeypatch provider_presets.STORE_PATH'
        )
    return DEFAULT_STORE_PATH

_MEMORY_STATE: dict[str, object] = {'activeId': '', 'profiles': []}
_MEMORY_KEYS: dict[str, str] = {}

_PORT_ONLY_RE = re.compile(r'^:?(\d{1,5})$')
_HOST_PORT_RE = re.compile(r'^([a-zA-Z0-9.-]+):(\d{1,5})(/.*)?$')


def reset_memory_store():
    """Reset the offline/demo in-memory store (used in tests)."""
    _MEMORY_STATE['activeId'] = ''
    _MEMORY_STATE['profiles'] = []
    _MEMORY_KEYS.clear()


def _normalize_endpoint(raw: str) -> str:
    url = raw.strip()
    if not url:
        return ''
    m_port = _PORT_ONLY_RE.fullmatch(url)
    if m_port:
        port = int(m_port.group(1))
        if 1 <= port <= 65535:
            return f'http://127.0.0.1:{port}/v1'
        raise ValueError('端口号需在 1 到 65535 之间')
    if '://' not in url:
        m_hp = _HOST_PORT_RE.fullmatch(url)
        if m_hp:
            host, port_s, rest = m_hp.group(1), m_hp.group(2), m_hp.group(3) or ''
            port = int(port_s)
            if not (1 <= port <= 65535):
                raise ValueError('端口号需在 1 到 65535 之间')
            scheme = 'http' if host in ('localhost', '127.0.0.1') else 'https'
            suffix = rest.rstrip('/') if rest else '/v1'
            return f'{scheme}://{host}:{port}{suffix}'
    return url.rstrip('/')


def _default_name(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or url
    return f'{host}:{parts.port}' if parts.port else host


def custom_fields(payload):
    raw_url = payload.get('endpoint', '')
    key = payload.get('apiKey', '')
    raw_name = payload.get('name', '')
    if not isinstance(raw_url, str) or not isinstance(key, str) or not isinstance(raw_name, str):
        raise ValueError('请检查自定义接口名称、地址和密钥')
    url = _normalize_endpoint(raw_url)
    key = key.strip()
    name = raw_name.strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError('接口地址或端口格式不正确') from None
    if (parts.scheme not in ('https', 'http') or not parts.hostname or parts.username is not None
            or port == 0 or any(c in url for c in ('?', '#', '\\'))
            or not url.isprintable() or any(c.isspace() for c in url)):
        raise ValueError('请填写 HTTP/HTTPS 接口地址或本机端口号（如 8080），不含账号、查询参数或片段')
    if key and (not key.isascii() or not key.isprintable()):
        raise ValueError('API Key 格式不正确')
    if key and parts.scheme == 'http' and parts.hostname not in ('localhost', '127.0.0.1', '::1'):
        raise ValueError('携带密钥时请使用 HTTPS 或本机回环地址')
    if not name:
        name = _default_name(url)
    if len(name) > 48:
        name = name[:48].strip()
    return name, url, key


def _cred_target(profile_id: str) -> str:
    if not isinstance(profile_id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{2,48}', profile_id):
        raise ValueError('无效的配置标识')
    return CRED_PREFIX + profile_id


def _vault_read(profile_id: str) -> str:
    name = _cred_target(profile_id)
    try:
        import pywintypes
        import win32cred as vault
    except ImportError:
        return ''
    try:
        raw = vault.CredRead(name, vault.CRED_TYPE_GENERIC)['CredentialBlob']
        key = raw.decode('utf-16-le') if isinstance(raw, bytes) else raw
        if key and key.strip() and key.isascii() and key.isprintable():
            return key.strip()
    except (pywintypes.error, OSError, UnicodeError, KeyError):
        pass
    return ''


def _vault_write(profile_id: str, key: str):
    name = _cred_target(profile_id)
    try:
        import pywintypes
        import win32cred as vault
    except ImportError:
        raise RuntimeError('保存密钥需要本机的 pywin32') from None
    if len(key.encode('utf-16-le')) > 2560:
        raise ValueError('API Key 过长，无法保存到 Windows 凭据管理器')
    try:
        vault.CredWrite(dict(
            Type=vault.CRED_TYPE_GENERIC,
            TargetName=name,
            UserName='Agent Bench',
            CredentialBlob=key,
            Persist=vault.CRED_PERSIST_LOCAL_MACHINE,
        ), 0)
    except (pywintypes.error, OSError, ValueError):
        raise RuntimeError('无法保存 API Key，请检查 Windows 凭据管理器') from None


def _vault_delete(profile_id: str):
    name = _cred_target(profile_id)
    try:
        import pywintypes
        import win32cred as vault
    except ImportError:
        return
    try:
        vault.CredDelete(name, vault.CRED_TYPE_GENERIC, 0)
    except pywintypes.error as exc:
        if exc.winerror != 1168:
            pass
    except OSError:
        pass


def _load_store(*, live: bool) -> dict[str, object]:
    if not live:
        return {
            'activeId': str(_MEMORY_STATE.get('activeId') or ''),
            'profiles': [dict(p) for p in (_MEMORY_STATE.get('profiles') or [])],
        }
    path = _store_path()
    if not path.is_file():
        return {'activeId': '', 'profiles': []}
    try:
        raw = json.loads(path.read_text('utf-8'))
    except (OSError, ValueError):
        return {'activeId': '', 'profiles': []}
    if not isinstance(raw, dict):
        return {'activeId': '', 'profiles': []}
    profiles = []
    seen = set()
    for item in raw.get('profiles') or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get('id') or '').strip()
        endpoint = str(item.get('endpoint') or '').strip()
        name = str(item.get('name') or '').strip()
        if not pid or pid in seen or not endpoint:
            continue
        seen.add(pid)
        profiles.append({
            'id': pid,
            'name': name or _default_name(endpoint),
            'endpoint': endpoint,
            'hasKey': bool(item.get('hasKey')),
        })
    active_id = str(raw.get('activeId') or '').strip()
    if active_id not in seen:
        active_id = profiles[0]['id'] if profiles else ''
    return {'activeId': active_id, 'profiles': profiles}


def _save_store(data: dict[str, object], *, live: bool):
    if not live:
        _MEMORY_STATE['activeId'] = str(data.get('activeId') or '')
        _MEMORY_STATE['profiles'] = [dict(p) for p in (data.get('profiles') or [])]
        return
    payload = {
        'activeId': str(data.get('activeId') or ''),
        'profiles': [
            {
                'id': p['id'],
                'name': p['name'],
                'endpoint': p['endpoint'],
                'hasKey': bool(p.get('hasKey')),
            }
            for p in (data.get('profiles') or [])
        ],
    }
    path = _store_path(writing=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), 'utf-8')


def list_profiles(*, live: bool) -> dict[str, object]:
    data = _load_store(live=live)
    return {
        'activeId': data['activeId'],
        'profiles': data['profiles'],
        'saved': live,
    }


def custom_settings(payload, *, live: bool):
    p = payload or {}
    action = str(p.get('action') or 'list').strip().lower()
    data = _load_store(live=live)
    profiles: list[dict[str, object]] = list(data['profiles'])
    active_id: str = str(data['activeId'] or '')

    if action in ('list', 'load'):
        return {'activeId': active_id, 'profiles': profiles, 'saved': live}

    if action == 'select':
        pid = str(p.get('id') or '').strip()
        if not any(item['id'] == pid for item in profiles):
            raise ValueError('未找到指定的自定义配置')
        data['activeId'] = pid
        _save_store(data, live=live)
        return {'activeId': pid, 'profiles': profiles, 'saved': live}

    if action == 'delete':
        pid = str(p.get('id') or '').strip()
        next_profiles = [item for item in profiles if item['id'] != pid]
        if len(next_profiles) == len(profiles):
            raise ValueError('未找到要删除的自定义配置')
        if live:
            _vault_delete(pid)
        else:
            _MEMORY_KEYS.pop(pid, None)
        next_active = active_id if any(item['id'] == active_id for item in next_profiles) else (
            next_profiles[0]['id'] if next_profiles else ''
        )
        data = {'activeId': next_active, 'profiles': next_profiles}
        _save_store(data, live=live)
        return {'activeId': next_active, 'profiles': next_profiles, 'saved': live}

    if action == 'save':
        name, url, key = custom_fields(p)
        clear_key = bool(p.get('clearKey'))
        pid = str(p.get('id') or '').strip()
        existing = next((item for item in profiles if item['id'] == pid), None) if pid else None
        if existing is None:
            pid = 'cp_' + secrets.token_hex(4)
            has_key = False
            if key:
                if live:
                    _vault_write(pid, key)
                else:
                    _MEMORY_KEYS[pid] = key
                has_key = True
            profile = {'id': pid, 'name': name, 'endpoint': url, 'hasKey': has_key}
            profiles.append(profile)
        else:
            has_key = bool(existing.get('hasKey'))
            if clear_key:
                if live:
                    _vault_delete(pid)
                else:
                    _MEMORY_KEYS.pop(pid, None)
                has_key = False
            elif key:
                if live:
                    _vault_write(pid, key)
                else:
                    _MEMORY_KEYS[pid] = key
                has_key = True
            existing['name'] = name
            existing['endpoint'] = url
            existing['hasKey'] = has_key
            profile = existing
        data = {'activeId': pid, 'profiles': profiles}
        _save_store(data, live=live)
        return {'profile': profile, 'activeId': pid, 'profiles': profiles, 'saved': live}

    raise ValueError('未知配置操作')


def resolve(payload, *, live: bool):
    """Resolve active or specified custom provider endpoint and API key."""
    if payload.get('mode', 'http') != 'http':
        return payload
    if 'providerId' not in payload and 'provider' not in payload and payload.get('endpoint'):
        return payload
    protocol = payload.get('protocol', 'openai')
    if protocol not in ('openai', 'responses', 'anthropic', 'gemini'):
        raise ValueError('请选择支持的 HTTP 协议')
    if not live:
        return dict(payload, endpoint='https://custom-demo.invalid/v1', apiKey='')
    data = _load_store(live=True)
    profiles = data['profiles']
    pid = str(payload.get('providerId') or payload.get('provider') or data['activeId'] or '').strip()
    profile = next((item for item in profiles if item['id'] == pid), None)
    if profile is None and profiles:
        profile = next((item for item in profiles if item['id'] == data['activeId']), profiles[0])
    if profile is None:
        raise ValueError('请先点击左上角设置按钮配置自定义接口地址与 Key')
    api_key = _vault_read(profile['id']) if profile.get('hasKey') else ''
    return dict(payload, endpoint=profile['endpoint'], apiKey=api_key)
