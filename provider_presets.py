"""User-defined custom HTTP provider configs. Secrets stay in Windows Credential Manager."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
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
_STORE_LOCK = threading.RLock()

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


def _slot(nonce, url, keyed, owner=''):
    # The address, owning profile and credential state are part of the vault
    # lookup name. A damaged JSON address cannot redirect an existing slot.
    value = json.dumps([nonce, url, keyed, owner], separators=(',', ':')).encode()
    return nonce + '_' + hashlib.sha256(value).hexdigest()[:16]


def _valid_profile(item):
    if not isinstance(item, dict) or type(item.get('hasKey')) is not bool:
        return False
    if not all(isinstance(item.get(k), str) for k in ('id', 'name', 'endpoint')):
        return False
    pid, url, keyed = item['id'], item['endpoint'], item['hasKey']
    try:
        _cred_target(pid)
        if custom_fields(dict(endpoint=url, apiKey='check' if keyed else ''))[1] != url:
            return False
    except ValueError:
        return False
    rev = item.get('revision')
    if rev is None:  # Existing installations keep their original vault slot until rotation.
        return 'revision' not in item and bool(re.fullmatch('cp_[0-9a-f]{8}', pid))
    if not isinstance(rev, str) or not re.fullmatch(r'(cp|rv)_[0-9a-f]{16}_[0-9a-f]{16}', rev):
        return False
    if rev.startswith('cp_') and pid != rev:
        return False
    return rev == _slot(rev.rsplit('_', 1)[0], url, keyed, '' if rev == pid else pid)


@contextmanager
def _writer_lock():
    # Lock a stable sidecar, not the inode replaced by the atomic publish.
    path = _store_path(writing=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + '.lock').open('a+b') as guard:
        guard.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        except OSError:
            raise RuntimeError('服务商配置忙，请刷新后重试') from None
        yield  # Closing the file releases the lock, including on exceptions.


def _load_store(*, live: bool, strict: bool = False) -> dict[str, object]:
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
        if strict:
            raise ValueError('服务商配置无法读取，已保留原文件，请先核对或恢复配置') from None
        return {'activeId': '', 'profiles': []}
    if not isinstance(raw, dict) or not isinstance(raw.get('profiles'), list):
        if strict:
            raise ValueError('服务商配置格式异常，已停止写入')
        return {'activeId': '', 'profiles': []}
    profiles = []
    seen = set()
    for item in raw.get('profiles') or []:
        if not _valid_profile(item):
            if strict:
                raise ValueError('服务商配置损坏，请核对地址和密钥后恢复配置')
            return {'activeId': '', 'profiles': []}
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
            **({'revision': item['revision']} if 'revision' in item else {}),
        })
    if strict and len(profiles) != len(raw['profiles']):
        raise ValueError('服务商配置不完整或重复，已停止写入')
    active_id = str(raw.get('activeId') or '').strip()
    if (profiles or active_id) and active_id not in seen:
        if strict:
            raise ValueError('服务商选择已失效，未切换到其他渠道')
        active_id = ''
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
                **({'revision': p['revision']} if 'revision' in p else {}),
            }
            for p in (data.get('profiles') or [])
        ],
    }
    path = _store_path(writing=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), 'utf-8')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def list_profiles(*, live: bool) -> dict[str, object]:
    data = _load_store(live=live)
    return {
        'activeId': data['activeId'],
        'profiles': data['profiles'],
        'saved': live,
    }


def custom_settings(payload, *, live: bool):
    write = str((payload or {}).get('action', '')).strip().lower() in ('select','save','delete')
    with _STORE_LOCK, (_writer_lock() if live and write else nullcontext()):
        return _custom_settings(payload, live=live)


def _custom_settings(payload, *, live: bool):
    p = payload or {}
    action = str(p.get('action') or 'list').strip().lower()
    data = _load_store(live=live, strict=action not in ('list', 'load'))
    profiles: list[dict[str, object]] = list(data['profiles'])
    active_id: str = str(data['activeId'] or '')

    if action in ('list', 'load'):
        return {'activeId': active_id, 'profiles': profiles, 'saved': live}

    if 'expectedRevision' in p and p.get('id'):
        current = next((row for row in profiles if row['id'] == p['id']), None)
        if not current or current.get('revision', '') != p['expectedRevision']:
            raise ValueError('配置已更新，请刷新后重新确认')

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
        next_active = active_id if any(item['id'] == active_id for item in next_profiles) else (
            next_profiles[0]['id'] if next_profiles else ''
        )
        data = {'activeId': next_active, 'profiles': next_profiles}
        _save_store(data, live=live)
        removed = next(row for row in profiles if row['id'] == pid)
        if removed['hasKey']:
            (_vault_delete if live else _MEMORY_KEYS.pop)(removed.get('revision', pid))
        return {'activeId': next_active, 'profiles': next_profiles, 'saved': live}

    if action == 'save':
        name, url, key = custom_fields(p)
        clear_key = bool(p.get('clearKey'))
        pid = str(p.get('id') or '').strip()
        existing = next((item for item in profiles if item['id'] == pid), None) if pid else None
        if pid and not existing:
            raise ValueError('此配置已删除，请重新选择服务商')
        if clear_key and key:
            raise ValueError('请勿同时清除和替换密钥')
        saved = bool(existing and existing['hasKey'])
        changed = bool(existing and existing['endpoint'] != url)
        if changed and saved and not (key or clear_key):
            raise ValueError('接口地址或端口已改变，请重新输入新地址的密钥或明确清除原密钥')
        # Copy on write: even a same-address rotation gets a fresh key slot.
        # Renaming changes neither history nor the credential generation.
        old_slot = existing.get('revision', pid) if existing else None
        keyed = bool(key or (saved and not clear_key))
        if not existing or changed:
            pid = _slot('cp_' + secrets.token_hex(8), url, keyed)
            revision = pid
        elif key or clear_key:
            revision = _slot('rv_' + secrets.token_hex(8), url, keyed, pid)
        else:
            revision = existing.get('revision')
        if (not existing or changed or key or clear_key) and any(
                revision in (row['id'], row.get('revision')) for row in profiles):
            raise ValueError('配置标识冲突，请重试')
        profile = dict(id=pid, name=name, endpoint=url, hasKey=keyed)
        if revision:
            profile['revision'] = revision
        if existing:
            profiles[profiles.index(existing)] = profile
        else:
            profiles.append(profile)
        data = {'activeId': pid, 'profiles': profiles}
        retire = _vault_delete if live else _MEMORY_KEYS.pop
        if key:
            (_vault_write if live else _MEMORY_KEYS.__setitem__)(revision, key)
        try:
            _save_store(data, live=live)
        except Exception:
            if key:
                retire(revision)
            raise
        if saved and (changed or clear_key or key):
            retire(old_slot)
        return {'profile': profile, 'activeId': pid, 'profiles': profiles, 'saved': live}

    raise ValueError('未知配置操作')


def resolve(payload, *, live: bool):
    """Resolve active or specified custom provider endpoint and API key."""
    with _STORE_LOCK:
        return _resolve(payload, live=live)


def _resolve(payload, *, live: bool):
    if payload.get('mode', 'http') != 'http':
        return payload
    if 'providerId' not in payload and 'provider' not in payload and payload.get('endpoint'):
        return payload
    protocol = payload.get('protocol', 'openai')
    if protocol not in ('openai', 'responses', 'anthropic', 'gemini'):
        raise ValueError('请选择支持的 HTTP 协议')
    if not live:
        return dict(payload, endpoint='https://custom-demo.invalid/v1', apiKey='')
    if 'providerId' in payload and not payload['providerId']:
        raise ValueError('服务商选择为空，请重新选择')
    data = _load_store(live=True, strict=True)
    profiles = data['profiles']
    pid = str(payload.get('providerId') or payload.get('provider') or data['activeId'] or '').strip()
    profile = next((item for item in profiles if item['id'] == pid), None)
    if profile is None and profiles:
        raise ValueError('所选服务商不存在或已删除，未自动切换其他接口')
    if profile is None:
        raise ValueError('请先点击左上角设置按钮配置自定义接口地址与 Key')
    saved = profile.get('hasKey')
    custom_fields(dict(endpoint=profile['endpoint'], apiKey='check' if saved else ''))
    revision = profile.get('revision', '')
    if payload.get('providerRevision', revision) != revision:
        raise ValueError('服务商凭据已更新，请刷新列表后重新确认')
    api_key = _vault_read(revision or profile['id']) if saved else ''
    if saved and not api_key:
        raise ValueError('无法读取此渠道的已保存密钥，请重新配置，不会尝试匿名请求')
    return dict(payload, providerId=profile['id'], providerRevision=revision,
                endpoint=profile['endpoint'], apiKey=api_key)
